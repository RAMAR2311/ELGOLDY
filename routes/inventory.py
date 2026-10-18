import os
from werkzeug.utils import secure_filename
from flask import current_app, Blueprint, render_template, request, redirect, url_for, flash, abort, send_file, jsonify
from flask_login import login_required, current_user
from models import db, Product, StockAdjustment, ProductVariant
from decorators import admin_required, admin_or_bodega_required
import pandas as pd
from io import BytesIO

inventory_bp = Blueprint('inventory_bp', __name__)

def safe_float(val, default=0.0):
    if val is None:
        return default
    cleaned = str(val).strip().replace('$', '').replace(' ', '').replace(',', '')
    if not cleaned:
        return default
    try:
        return float(cleaned)
    except (ValueError, TypeError):
        return default

def safe_int(val, default=0):
    if val is None:
        return default
    cleaned = str(val).strip().replace('$', '').replace(' ', '').replace(',', '')
    if not cleaned:
        return default
    try:
        return int(float(cleaned))
    except (ValueError, TypeError):
        return default

@inventory_bp.route('/', methods=['GET'])
@login_required
@admin_or_bodega_required
def index():
    page = request.args.get('page', 1, type=int)
    per_page = 20

    tipo_filtro = request.args.get('tipo', 'insumo')
    
    query = Product.query
    if tipo_filtro != 'todos':
        query = query.filter_by(tipo_producto=tipo_filtro)

    # Paginación del listado principal
    paginacion = query.order_by(Product.nombre).paginate(
        page=page, per_page=per_page, error_out=False
    )
    productos = paginacion.items

    # --- KPIs de Inventario ---
    # Se calcula sobre los productos filtrados
    todos = query.all()
    total_productos = len(todos)

    valor_costo = 0.0
    valor_sugerido = 0.0
    for p in todos:
        if p.variantes:
            for v in p.variantes:
                costo = float(v.precio_costo or p.precio_costo or 0)
                sugerido = float(v.precio_sugerido or p.precio_sugerido or 0)
                stock = v.cantidad_stock or 0
                valor_costo += costo * stock
                valor_sugerido += sugerido * stock
        else:
            costo = float(p.precio_costo or 0)
            sugerido = float(p.precio_sugerido or 0)
            stock = p.cantidad_stock or 0
            valor_costo += costo * stock
            valor_sugerido += sugerido * stock

    return render_template(
        'inventory/index.html',
        productos=productos,
        paginacion=paginacion,
        total_productos=total_productos,
        valor_costo=valor_costo,
        valor_sugerido=valor_sugerido,
        tipo_filtro=tipo_filtro,
    )

@inventory_bp.route('/nuevo', methods=['GET', 'POST'])
@login_required
@admin_or_bodega_required
def nuevo():
    if request.method == 'POST':
        # --- Manejo de Imagen ---
        imagen_filename = None
        if 'imagen' in request.files:
            file = request.files['imagen']
            if file and file.filename != '':
                filename = secure_filename(file.filename)
                file.save(os.path.join(current_app.config['UPLOAD_FOLDER'], filename))
                imagen_filename = filename

        # Recibir variantes
        v_nombres = request.form.getlist('v_nombre[]')
        v_stocks = request.form.getlist('v_stock[]')
        v_costos = request.form.getlist('v_costo[]')
        v_mins = request.form.getlist('v_min[]')
        v_sugs = request.form.getlist('v_sug[]')

        # Si hay variantes, el stock base del producto maestro se ignora o se pone en 0
        stock_base = 0 if v_nombres else safe_int(request.form.get('cantidad_stock'), 0)

        cat_id = request.form.get('categoria_id')
        categoria_id_val = safe_int(cat_id, None) if cat_id and str(cat_id).strip() else None

        sku_val = (request.form.get('sku') or '').strip()
        nombre_val = (request.form.get('nombre') or '').strip()
        tipo_producto_val = request.form.get('tipo_producto', 'producto_final')

        nuevo_prod = Product(
            sku=sku_val,
            nombre=nombre_val,
            tipo_producto=tipo_producto_val,
            categoria_id=categoria_id_val,
            cantidad_stock=stock_base,
            precio_costo=safe_float(request.form.get('precio_costo'), 0.0),
            precio_minimo=safe_float(request.form.get('precio_minimo'), 0.0),
            precio_sugerido=safe_float(request.form.get('precio_sugerido'), 0.0),
            imagen=imagen_filename,
            observacion=request.form.get('observacion')
        )
        
        try:
            db.session.add(nuevo_prod)
            db.session.flush() # Para obtener el ID del producto
            
            # Crear variantes si existen
            for i in range(len(v_nombres)):
                if not v_nombres[i]: continue
                nueva_v = ProductVariant(
                    product_id=nuevo_prod.id,
                    nombre_variante=v_nombres[i],
                    cantidad_stock=safe_int(v_stocks[i] if i < len(v_stocks) else 0, 0),
                    precio_costo=safe_float(v_costos[i], float(nuevo_prod.precio_costo or 0)) if (i < len(v_costos) and v_costos[i]) else float(nuevo_prod.precio_costo or 0),
                    precio_minimo=safe_float(v_mins[i], float(nuevo_prod.precio_minimo or 0)) if (i < len(v_mins) and v_mins[i]) else float(nuevo_prod.precio_minimo or 0),
                    precio_sugerido=safe_float(v_sugs[i], float(nuevo_prod.precio_sugerido or 0)) if (i < len(v_sugs) and v_sugs[i]) else float(nuevo_prod.precio_sugerido or 0)
                )
                db.session.add(nueva_v)

            db.session.commit()
            
            # Crear ajuste inicial automáticamente en el Kardex
            ajuste_inicial = StockAdjustment(
                product_id=nuevo_prod.id,
                admin_id=current_user.id,
                tipo_movimiento='Creación Inicial' + (' (con Variantes)' if v_nombres else ''),
                stock_anterior=0,
                stock_nuevo=nuevo_prod.total_stock
            )
            db.session.add(ajuste_inicial)
            db.session.commit()

            # Sincronización de Recetas
            if nuevo_prod.tipo_producto == 'producto_final':
                from models import Receta
                r_insumos = request.form.getlist('receta_insumo_id[]')
                r_cants = request.form.getlist('receta_cantidad[]')
                for i in range(len(r_insumos)):
                    if r_insumos[i]:
                        receta = Receta(
                            producto_final_id=nuevo_prod.id,
                            insumo_id=int(r_insumos[i]),
                            cantidad_requerida=float(r_cants[i] or 1.0)
                        )
                        db.session.add(receta)
                db.session.commit()

            flash('Producto Maestro y sus subcategorías creados exitosamente.', 'success')
            return redirect(url_for('inventory_bp.index'))
        except Exception as e:
            db.session.rollback()
            flash(f'Error al intentar guardar el producto: {str(e)}', 'danger')
            
    insumos = Product.query.filter_by(tipo_producto='insumo').all()
    return render_template('inventory/form.html', insumos=insumos)

@inventory_bp.route('/editar/<int:id>', methods=['GET', 'POST'])
@login_required
@admin_or_bodega_required
def editar_producto(id):
    # get_or_404 protege la ruta en caso de que se envíe un ID inexistente en la URL
    producto = Product.query.get_or_404(id)
    
    if request.method == 'POST':
        try:
            stock_total_anterior = producto.total_stock
            
            # Actualizar Imagen si se sube una nueva
            if 'imagen' in request.files:
                file = request.files['imagen']
                if file and file.filename != '':
                    filename = secure_filename(file.filename)
                    file.save(os.path.join(current_app.config['UPLOAD_FOLDER'], filename))
                    producto.imagen = filename
                    
            # Datos básicos
            cat_id = request.form.get('categoria_id')
            producto.sku = (request.form.get('sku') or '').strip()
            producto.nombre = (request.form.get('nombre') or '').strip()
            producto.tipo_producto = request.form.get('tipo_producto', 'producto_final')
            producto.categoria_id = safe_int(cat_id, None) if cat_id and str(cat_id).strip() else None
            producto.precio_costo = safe_float(request.form.get('precio_costo'), 0.0)
            producto.precio_minimo = safe_float(request.form.get('precio_minimo'), 0.0)
            producto.precio_sugerido = safe_float(request.form.get('precio_sugerido'), 0.0)
            producto.observacion = request.form.get('observacion')
            
            # Sincronización de Variantes
            v_ids = request.form.getlist('variant_id[]')
            v_nombres = request.form.getlist('v_nombre[]')
            v_stocks = request.form.getlist('v_stock[]')
            v_costos = request.form.getlist('v_costo[]')
            v_mins = request.form.getlist('v_min[]')
            v_sugs = request.form.getlist('v_sug[]')

            ids_en_formulario = [safe_int(vid) for vid in v_ids if vid and str(vid).strip()]
            
            # 1. Eliminar las que ya no están en el formulario
            for v_existente in producto.variantes[:]:
                if v_existente.id not in ids_en_formulario:
                    db.session.delete(v_existente)
            
            # 2. Actualizar o crear
            if not v_nombres:
                # Si no hay variantes, el stock es el base
                producto.cantidad_stock = safe_int(request.form.get('cantidad_stock'), 0)
            else:
                # Si hay variantes, el stock base es 0
                producto.cantidad_stock = 0
                for i in range(len(v_nombres)):
                    nombre_v = v_nombres[i]
                    if not nombre_v: continue
                    
                    vid = v_ids[i] if i < len(v_ids) else None
                    stock_v = safe_int(v_stocks[i] if i < len(v_stocks) else 0, 0)
                    costo_v = safe_float(v_costos[i], float(producto.precio_costo or 0)) if (i < len(v_costos) and v_costos[i]) else float(producto.precio_costo or 0)
                    min_v = safe_float(v_mins[i], float(producto.precio_minimo or 0)) if (i < len(v_mins) and v_mins[i]) else float(producto.precio_minimo or 0)
                    sug_v = safe_float(v_sugs[i], float(producto.precio_sugerido or 0)) if (i < len(v_sugs) and v_sugs[i]) else float(producto.precio_sugerido or 0)

                    if vid and str(vid).strip():
                        # Actualizar existente
                        v_obj = ProductVariant.query.get(safe_int(vid))
                        if v_obj:
                            v_obj.nombre_variante = nombre_v
                            v_obj.cantidad_stock = stock_v
                            v_obj.precio_costo = costo_v
                            v_obj.precio_minimo = min_v
                            v_obj.precio_sugerido = sug_v
                    else:
                        # Crear nueva
                        nueva_v = ProductVariant(
                            product_id=producto.id,
                            nombre_variante=nombre_v,
                            cantidad_stock=stock_v,
                            precio_costo=costo_v,
                            precio_minimo=min_v,
                            precio_sugerido=sug_v
                        )
                        db.session.add(nueva_v)

            db.session.commit()
            
            # Sincronización de Recetas
            if producto.tipo_producto == 'producto_final':
                from models import Receta
                # 1. Limpiar recetas antiguas
                Receta.query.filter_by(producto_final_id=producto.id).delete()
                # 2. Agregar nuevas
                r_insumos = request.form.getlist('receta_insumo_id[]')
                r_cants = request.form.getlist('receta_cantidad[]')
                for i in range(len(r_insumos)):
                    if r_insumos[i] and str(r_insumos[i]).strip():
                        receta = Receta(
                            producto_final_id=producto.id,
                            insumo_id=safe_int(r_insumos[i]),
                            cantidad_requerida=safe_float(r_cants[i] if i < len(r_cants) else 1.0, 1.0)
                        )
                        db.session.add(receta)
                db.session.commit()
                
            # Registrar ajuste de stock si el TOTAL cambió
            stock_total_nuevo = producto.total_stock
            if stock_total_anterior != stock_total_nuevo:
                ajuste = StockAdjustment(
                    product_id=producto.id,
                    admin_id=current_user.id,
                    tipo_movimiento='Ajuste en Edición Maestro',
                    stock_anterior=stock_total_anterior,
                    stock_nuevo=stock_total_nuevo
                )
                db.session.add(ajuste)
                db.session.commit()
                
            flash('Producto Maestro actualizado correctamente.', 'success')
            return redirect(url_for('inventory_bp.index'))
        except Exception as e:
            db.session.rollback()
            current_app.logger.error(f"Error crítico al guardar producto {id}: {e}", exc_info=True)
            flash(f'Error al intentar guardar el producto: {str(e)}', 'danger')

    from models import Categoria
    categorias = Categoria.query.all()
    insumos = Product.query.filter_by(tipo_producto='insumo').all()
    # El objeto producto se pasa a Jinja para auto-poblar (pre-llenar) el formulario en modo edición
    return render_template('inventory/form.html', producto=producto, categorias=categorias, insumos=insumos)

@inventory_bp.route('/historial-ajustes')
@login_required
@admin_or_bodega_required
def historial_ajustes():
    ajustes = StockAdjustment.query.join(Product).order_by(StockAdjustment.fecha_ajuste.desc()).all()
    return render_template('inventory/historial_ajustes.html', ajustes=ajustes)

@inventory_bp.route('/ver/<int:id>', methods=['GET'])
@login_required
@admin_or_bodega_required
def ver_producto(id):
    producto = Product.query.get_or_404(id)
    ajustes = StockAdjustment.query.filter_by(product_id=id).order_by(StockAdjustment.fecha_ajuste.desc()).all()
    return render_template('inventory/ver.html', producto=producto, ajustes=ajustes)

@inventory_bp.route('/ajuste_stock/<int:id>', methods=['POST'])
@login_required
@admin_or_bodega_required
def ajuste_stock(id):
    producto = Product.query.get_or_404(id)
    cantidad_str = request.form.get('cantidad', '0')
    try:
        cantidad = int(cantidad_str)
    except ValueError:
        cantidad = 0
        
    observacion = request.form.get('observacion', '')
    
    if cantidad > 0:
        ajuste = StockAdjustment(
            product_id=producto.id,
            admin_id=current_user.id,
            tipo_movimiento='Ingreso Manual',
            stock_anterior=producto.cantidad_stock,
            stock_nuevo=producto.cantidad_stock + cantidad
        )
        producto.cantidad_stock += cantidad
        if observacion:
            producto.observacion = observacion
        db.session.add(ajuste)
        db.session.commit()
        flash(f'Ingreso registrado: se agregaron {cantidad} unidades.', 'success')
    else:
        flash('La cantidad a ingresar debe ser mayor a 0.', 'warning')
        
    return redirect(url_for('inventory_bp.ver_producto', id=producto.id))

@inventory_bp.route('/eliminar/<int:id>', methods=['POST'])
@login_required
@admin_or_bodega_required
def eliminar_producto(id):
    producto = Product.query.get_or_404(id)
        
    from models import SaleDetail
    
    # 1. Validación de seguridad en cascada (No eliminar lo que tiene historia financiera/logística)
    if SaleDetail.query.filter_by(product_id=producto.id).first():
        flash('Acción denegada: El producto ya está vinculado a Historial de Ventas. Sugerencia: Ajustar stock a 0.', 'warning')
        return redirect(url_for('inventory_bp.index'))
        
    try:
        # 2. Purgar dependencias suaves (Ajustes de Kardex)
        for ajuste in producto.ajustes_stock:
            db.session.delete(ajuste)
            
        # 3. Eliminar el producto madre (las Variantes se van automáticamente por regla delete-orphan de SQLAlchemy)
        nombre = producto.nombre
        db.session.delete(producto)
        db.session.commit()
        flash(f'Producto "{nombre}" fue borrado permanentemente del inventario.', 'success')
    except Exception as e:
        db.session.rollback()
        flash(f'Ocurrió un error bloqueante en la base de datos: {str(e)}', 'danger')
        
    return redirect(url_for('inventory_bp.index'))

@inventory_bp.route('/producto/<int:id>/agregar_variante', methods=['POST'])
@login_required
@admin_or_bodega_required
def agregar_variante(id):
    producto = Product.query.get_or_404(id)
    nombre_variante = (request.form.get('nombre_variante') or '').strip()
    cantidad_stock = safe_int(request.form.get('cantidad_stock'), 0)
    
    precio_costo_req = request.form.get('precio_costo')
    precio_minimo_req = request.form.get('precio_minimo')
    precio_sugerido_req = request.form.get('precio_sugerido')

    if not nombre_variante:
        flash('El nombre de la variante es obligatorio.', 'danger')
        return redirect(url_for('inventory_bp.index'))

    nueva_variante = ProductVariant(
        product_id=producto.id,
        nombre_variante=nombre_variante,
        cantidad_stock=cantidad_stock,
        precio_costo=safe_float(precio_costo_req, float(producto.precio_costo or 0)) if precio_costo_req and str(precio_costo_req).strip() else producto.precio_costo,
        precio_minimo=safe_float(precio_minimo_req, float(producto.precio_minimo or 0)) if precio_minimo_req and str(precio_minimo_req).strip() else producto.precio_minimo,
        precio_sugerido=safe_float(precio_sugerido_req, float(producto.precio_sugerido or 0)) if precio_sugerido_req and str(precio_sugerido_req).strip() else producto.precio_sugerido
    )
    try:
        db.session.add(nueva_variante)
        db.session.commit()
        flash(f'Variante "{nombre_variante}" agregada con éxito.', 'success')
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error al agregar variante a producto {id}: {e}", exc_info=True)
        flash('Error al agregar la variante.', 'danger')

    return redirect(url_for('inventory_bp.index'))

@inventory_bp.route('/variante/<int:id>/editar', methods=['POST'])
@login_required
@admin_or_bodega_required
def editar_variante(id):
    variante = ProductVariant.query.get_or_404(id)
    
    nombre_v = request.form.get('nombre_variante')
    if nombre_v and nombre_v.strip():
        variante.nombre_variante = nombre_v.strip()
        
    stock_req = request.form.get('cantidad_stock')
    if stock_req is not None and str(stock_req).strip() != '':
        variante.cantidad_stock = safe_int(stock_req, variante.cantidad_stock or 0)
    
    precio_costo_req = request.form.get('precio_costo')
    precio_minimo_req = request.form.get('precio_minimo')
    precio_sugerido_req = request.form.get('precio_sugerido')
    
    if precio_costo_req is not None and str(precio_costo_req).strip() != '':
        variante.precio_costo = safe_float(precio_costo_req, float(variante.precio_costo or 0))
    if precio_minimo_req is not None and str(precio_minimo_req).strip() != '':
        variante.precio_minimo = safe_float(precio_minimo_req, float(variante.precio_minimo or 0))
    if precio_sugerido_req is not None and str(precio_sugerido_req).strip() != '':
        variante.precio_sugerido = safe_float(precio_sugerido_req, float(variante.precio_sugerido or 0))
    
    try:
        db.session.commit()
        flash('Variante editada con éxito.', 'success')
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error al editar variante {id}: {e}", exc_info=True)
        flash('Error al editar la variante.', 'danger')
        
    return redirect(url_for('inventory_bp.index'))

@inventory_bp.route('/variante/<int:id>/eliminar', methods=['POST'])
@login_required
@admin_or_bodega_required
def eliminar_variante(id):
    variante = ProductVariant.query.get_or_404(id)
    
    from models import SaleDetail
    # Validar si ya hay ventas facturadas con esta variante para evitar conflictos en el Balance Financiero
    if SaleDetail.query.filter_by(variant_id=variante.id).first():
        flash('Acción denegada: No se puede eliminar una variante que tiene ventas facturadas (por integridad financiera). Sugerencia: Actualiza su stock a 0.', 'warning')
        return redirect(url_for('inventory_bp.index'))
        
    try:
        nombre = variante.nombre_variante
        db.session.delete(variante)
        db.session.commit()
        flash(f'La subcategoría "{nombre}" fue borrada exitosamente.', 'success')
    except Exception as e:
        db.session.rollback()
        flash(f'Error grave en servidor al eliminar la variante: {str(e)}', 'danger')
        
    return redirect(url_for('inventory_bp.index'))

@inventory_bp.route('/plantilla-importacion')
@login_required
@admin_or_bodega_required
def descargar_plantilla():
    # Crear un DataFrame de estructura requerida
    df = pd.DataFrame(columns=['sku', 'nombre', 'subcategoria', 'cantidad_stock', 'precio_costo', 'precio_minimo', 'precio_sugerido', 'observacion'])
    
    # Filas de ejemplo para guiar al usuario
    df.loc[0] = ['SKU-EJEMPLO-01', 'Audífonos Bluetooth Inalambricos', '', 50, 10000, 14000, 20000, 'Producto sencillo sin variantes']
    df.loc[1] = ['SKU-EJEMPLO-02', 'Cargador Original Carga Rápida', 'Color Negro', 100, 5000, 7500, 12000, 'Ejemplo de Variante/Subcategoría']
    df.loc[2] = ['SKU-EJEMPLO-02', 'Cargador Original Carga Rápida', 'Color Blanco', 30, 5000, 7500, 12000, 'Se agrupará al mismo SKU']
    
    output = BytesIO()
    df.to_excel(output, index=False, engine='openpyxl')
    output.seek(0)
    
    return send_file(output, download_name="plantilla_importacion.xlsx", as_attachment=True)

@inventory_bp.route('/importar', methods=['POST'])
@login_required
@admin_or_bodega_required
def importar_inventario():
    if 'archivo' not in request.files:
        flash('No se seleccionó ningún archivo.', 'danger')
        return redirect(url_for('inventory_bp.index'))
        
    archivo = request.files['archivo']
    if archivo.filename == '':
        flash('Ningún archivo seleccionado.', 'danger')
        return redirect(url_for('inventory_bp.index'))
        
    if not (archivo.filename.endswith('.xlsx') or archivo.filename.endswith('.csv')):
        flash('Formato no válido. Solo debes subir archivos .xlsx o .csv', 'warning')
        return redirect(url_for('inventory_bp.index'))
        
    try:
        # Lectura con pandas según la extensión
        if archivo.filename.endswith('.csv'):
            df = pd.read_csv(archivo)
        else:
            df = pd.read_excel(archivo)
            
        required_cols = ['sku', 'nombre', 'cantidad_stock', 'precio_costo', 'precio_minimo', 'precio_sugerido', 'observacion']
        
        # Limpieza de encabezados para evitar problemas por mayúsculas o espacios accidentales
        df.columns = [str(c).strip().lower() for c in df.columns]
        
        missing = [c for c in required_cols if c not in df.columns]
        if missing:
            flash(f"El archivo rechazado. Faltan las siguientes columnas: {', '.join(missing)}", 'danger')
            return redirect(url_for('inventory_bp.index'))
            
        if 'subcategoria' not in df.columns:
            df['subcategoria'] = ''
            
        creados = 0
        actualizados = 0
        
        for idx, row in df.iterrows():
            sku_raw = str(row['sku']).strip()
            if not sku_raw or sku_raw.lower() == 'nan':
                continue
                
            # Limpiar cantidades para evitar errores NaN o Nulls
            cant = int(row['cantidad_stock']) if pd.notna(row['cantidad_stock']) else 0
            costo = float(row['precio_costo']) if pd.notna(row['precio_costo']) else 0.0
            minimo = float(row['precio_minimo']) if pd.notna(row['precio_minimo']) else 0.0
            sugerido = float(row['precio_sugerido']) if pd.notna(row['precio_sugerido']) else 0.0
            nombre_val = str(row['nombre']).strip()
            
            subcat_val = str(row['subcategoria']).strip() if 'subcategoria' in row and pd.notna(row['subcategoria']) else ''
            if subcat_val.lower() == 'nan': subcat_val = ''
            
            obs_val = str(row['observacion']).strip() if pd.notna(row['observacion']) else ''
            if obs_val.lower() == 'nan':
                obs_val = ''

            prod = Product.query.filter_by(sku=sku_raw).first()
            
            if prod:
                # Si EXISTE el producto padre
                if subcat_val:
                    variante = ProductVariant.query.filter_by(product_id=prod.id, nombre_variante=subcat_val).first()
                    if variante:
                        # Actualizar variante existente
                        stock_anterior = variante.cantidad_stock
                        variante.cantidad_stock += cant
                        variante.precio_costo = costo
                        variante.precio_minimo = minimo
                        variante.precio_sugerido = sugerido
                        
                        if cant > 0:
                            ajuste = StockAdjustment(
                                product_id=prod.id,
                                admin_id=current_user.id,
                                tipo_movimiento=f'Ingreso Masivo Subcategoría {subcat_val}',
                                stock_anterior=stock_anterior,
                                stock_nuevo=variante.cantidad_stock
                            )
                            db.session.add(ajuste)
                        actualizados += 1
                    else:
                        # Crear nueva variante dentro del producto existente
                        nueva_variante = ProductVariant(
                            product_id=prod.id,
                            nombre_variante=subcat_val,
                            cantidad_stock=cant,
                            precio_costo=costo,
                            precio_minimo=minimo,
                            precio_sugerido=sugerido
                        )
                        db.session.add(nueva_variante)
                        # También sumar al historial para el Kardex
                        ajuste = StockAdjustment(
                            product_id=prod.id,
                            admin_id=current_user.id,
                            tipo_movimiento=f'Creación Excel Subcategoría {subcat_val}',
                            stock_anterior=0,
                            stock_nuevo=cant
                        )
                        db.session.add(ajuste)
                        creados += 1
                else:
                    # Sin variante, actualizar producto base
                    stock_anterior = prod.cantidad_stock
                    prod.cantidad_stock += cant
                    prod.precio_costo = costo
                    prod.precio_minimo = minimo
                    prod.precio_sugerido = sugerido
                    prod.nombre = nombre_val 
                    prod.observacion = obs_val
                    
                    if cant > 0:
                        ajuste = StockAdjustment(
                            product_id=prod.id,
                            admin_id=current_user.id,
                            tipo_movimiento='Suma por Ingreso Masivo (Excel)',
                            stock_anterior=stock_anterior,
                            stock_nuevo=prod.cantidad_stock
                        )
                        db.session.add(ajuste)
                    actualizados += 1
            else:
                # CREAR NUEVO PRODUCTO MAESTRO
                nuevo_prod = Product(
                    sku=sku_raw,
                    nombre=nombre_val,
                    tipo_producto='producto_final',
                    cantidad_stock=cant if not subcat_val else 0, # Si provee subcat, todo el stock se va a la subcat
                    precio_costo=costo,
                    precio_minimo=minimo,
                    precio_sugerido=sugerido,
                    observacion=obs_val
                )
                db.session.add(nuevo_prod)
                db.session.flush() # Generar ID autoincremental
                
                if subcat_val:
                    # Insertar variante atada al nuevo producto
                    nueva_variante = ProductVariant(
                        product_id=nuevo_prod.id,
                        nombre_variante=subcat_val,
                        cantidad_stock=cant,
                        precio_costo=costo,
                        precio_minimo=minimo,
                        precio_sugerido=sugerido
                    )
                    db.session.add(nueva_variante)
                    
                    ajuste = StockAdjustment(
                        product_id=nuevo_prod.id,
                        admin_id=current_user.id,
                        tipo_movimiento=f'Cr. Inicial Excel + Subcat {subcat_val}',
                        stock_anterior=0,
                        stock_nuevo=cant
                    )
                    db.session.add(ajuste)
                else:
                    ajuste = StockAdjustment(
                        product_id=nuevo_prod.id,
                        admin_id=current_user.id,
                        tipo_movimiento='Creación Inicial (Excel)',
                        stock_anterior=0,
                        stock_nuevo=nuevo_prod.cantidad_stock
                    )
                    db.session.add(ajuste)
                creados += 1
                
        db.session.commit()
        flash(f'Carga masiva completada exitosamente. Productos creados: {creados} | Agregados a stock existente: {actualizados}.', 'success')
        
    except Exception as e:
        db.session.rollback()
        flash(f'Ocurrió un error leyendo las filas de tu archivo: {str(e)}', 'danger')
        
    return redirect(url_for('inventory_bp.index'))

@inventory_bp.route('/api/search')
@login_required
@admin_or_bodega_required
def api_search():
    query = request.args.get('q', '').strip()
    
    if len(query) < 2:
        return jsonify([])
    
    from sqlalchemy import or_
    productos = Product.query.filter(
        or_(
            Product.sku.ilike(f'%{query}%'),
            Product.nombre.ilike(f'%{query}%')
        )
    ).limit(10).all()
    
    results = []
    for p in productos:
        results.append({
            'id': p.id,
            'sku': p.sku,
            'nombre': p.nombre,
            'stock': p.total_stock,
            'url': url_for('inventory_bp.ver_producto', id=p.id)
        })
    
    return jsonify(results)
