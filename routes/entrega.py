from flask import Blueprint, render_template, request, redirect, url_for, flash, abort, jsonify
from flask_login import login_required, current_user
from models import db, Product, ProductVariant, DeliveryInventory, DeliveryInventoryItem, StockAdjustment, obtener_hora_bogota
from decorators import admin_required
import datetime

entrega_bp = Blueprint('entrega_bp', __name__)

MESES = {
    1: 'Enero', 2: 'Febrero', 3: 'Marzo', 4: 'Abril',
    5: 'Mayo', 6: 'Junio', 7: 'Julio', 8: 'Agosto',
    9: 'Septiembre', 10: 'Octubre', 11: 'Noviembre', 12: 'Diciembre'
}

def safe_int(val, default=0):
    if val is None:
        return default
    cleaned = str(val).strip().replace(',', '').replace(' ', '')
    try:
        return int(float(cleaned))
    except (ValueError, TypeError):
        return default

@entrega_bp.route('/', methods=['GET'])
@login_required
@admin_required
def index():
    """Listado histórico de entregas de inventario mensuales al administrador."""
    anio_filtro = request.args.get('anio', type=int)
    
    query = DeliveryInventory.query
    if anio_filtro:
        query = query.filter_by(anio=anio_filtro)
    
    entregas = query.order_by(DeliveryInventory.anio.desc(), DeliveryInventory.mes.desc(), DeliveryInventory.id.desc()).all()
    
    # Obtener lista de años existentes para filtro
    anios_existentes = db.session.query(DeliveryInventory.anio).distinct().order_by(DeliveryInventory.anio.desc()).all()
    anios = [a[0] for a in anios_existentes]
    if not anios:
        anios = [obtener_hora_bogota().year]

    return render_template(
        'entrega/index.html',
        entregas=entregas,
        meses=MESES,
        anios=anios,
        anio_filtro=anio_filtro,
        ahora=obtener_hora_bogota()
    )

@entrega_bp.route('/nueva', methods=['GET', 'POST'])
@login_required
@admin_required
def nueva():
    """Formulario para preparar y registrar la entrega mensual comparando físico vs sistema."""
    ahora = obtener_hora_bogota()

    if request.method == 'POST':
        try:
            mes = request.form.get('mes', type=int)
            anio = request.form.get('anio', type=int)
            titulo = request.form.get('titulo', '').strip()
            observaciones = request.form.get('observaciones', '').strip()
            actualizar_stock_sistema = request.form.get('actualizar_stock_sistema') == 'on'

            if not mes or not (1 <= mes <= 12):
                mes = ahora.month
            if not anio or anio < 2020:
                anio = ahora.year

            if not titulo:
                titulo = f"Entrega Mensual {MESES.get(mes, '')} {anio}"

            # Verificar si ya existe un registro para este mes y año (opcional advertencia o permitir)
            entrega = DeliveryInventory(
                admin_id=current_user.id,
                anio=anio,
                mes=mes,
                titulo=titulo,
                observaciones=observaciones,
                estado='completado',
                total_items=0,
                total_diferencias=0,
                fecha_registro=obtener_hora_bogota()
            )
            db.session.add(entrega)
            db.session.flush() # Obtener entrega.id

            # Procesar productos simples
            product_ids = request.form.getlist('product_ids[]')
            total_items = 0
            total_diferencias = 0

            for pid_str in product_ids:
                try:
                    pid = int(pid_str)
                except (ValueError, TypeError):
                    continue
                
                prod = Product.query.get(pid)
                if not prod or prod.variantes: # Los que tienen variantes se procesan abajo
                    continue
                
                stock_sistema_val = prod.cantidad_stock or 0
                campo_fisico = f"stock_fisico_{pid}"
                campo_notas = f"notas_{pid}"
                
                fisico_str = request.form.get(campo_fisico)
                if fisico_str is None or fisico_str.strip() == '':
                    continue
                
                stock_fisico_val = safe_int(fisico_str, stock_sistema_val)
                dif = stock_fisico_val - stock_sistema_val
                notas = request.form.get(campo_notas, '').strip()

                item = DeliveryInventoryItem(
                    delivery_id=entrega.id,
                    product_id=prod.id,
                    variant_id=None,
                    nombre_producto=prod.nombre,
                    sku=prod.sku,
                    tipo_producto=prod.tipo_producto,
                    stock_sistema=stock_sistema_val,
                    stock_fisico=stock_fisico_val,
                    diferencia=dif,
                    precio_costo=prod.precio_costo or 0.0,
                    notas=notas
                )
                db.session.add(item)
                total_items += 1
                if dif != 0:
                    total_diferencias += 1

                # Opcional: si el usuario marcó "actualizar stock del sistema al físico entregado"
                if actualizar_stock_sistema and dif != 0:
                    stock_ant = prod.cantidad_stock or 0
                    prod.cantidad_stock = stock_fisico_val
                    ajuste = StockAdjustment(
                        product_id=prod.id,
                        admin_id=current_user.id,
                        tipo_movimiento=f"Cierre Entrega Mensual ({MESES.get(mes)} {anio})",
                        stock_anterior=stock_ant,
                        stock_nuevo=stock_fisico_val,
                        fecha_ajuste=obtener_hora_bogota()
                    )
                    db.session.add(ajuste)

            # Procesar productos con variantes
            variant_ids = request.form.getlist('variant_ids[]')
            for vid_str in variant_ids:
                try:
                    vid = int(vid_str)
                except (ValueError, TypeError):
                    continue

                variante = ProductVariant.query.get(vid)
                if not variante:
                    continue
                
                prod = variante.producto
                stock_sistema_val = variante.cantidad_stock or 0
                campo_fisico = f"stock_fisico_var_{vid}"
                campo_notas = f"notas_var_{vid}"

                fisico_str = request.form.get(campo_fisico)
                if fisico_str is None or fisico_str.strip() == '':
                    continue

                stock_fisico_val = safe_int(fisico_str, stock_sistema_val)
                dif = stock_fisico_val - stock_sistema_val
                notas = request.form.get(campo_notas, '').strip()

                nombre_completo = f"{prod.nombre} ({variante.nombre_variante})"
                costo = variante.precio_costo if variante.precio_costo is not None else prod.precio_costo

                item = DeliveryInventoryItem(
                    delivery_id=entrega.id,
                    product_id=prod.id,
                    variant_id=variante.id,
                    nombre_producto=nombre_completo,
                    sku=prod.sku,
                    tipo_producto=prod.tipo_producto,
                    stock_sistema=stock_sistema_val,
                    stock_fisico=stock_fisico_val,
                    diferencia=dif,
                    precio_costo=costo or 0.0,
                    notas=notas
                )
                db.session.add(item)
                total_items += 1
                if dif != 0:
                    total_diferencias += 1

                if actualizar_stock_sistema and dif != 0:
                    stock_ant = variante.cantidad_stock or 0
                    variante.cantidad_stock = stock_fisico_val
                    ajuste = StockAdjustment(
                        product_id=prod.id,
                        admin_id=current_user.id,
                        tipo_movimiento=f"Cierre Entrega Mensual Var [{variante.nombre_variante}] ({MESES.get(mes)} {anio})",
                        stock_anterior=stock_ant,
                        stock_nuevo=stock_fisico_val,
                        fecha_ajuste=obtener_hora_bogota()
                    )
                    db.session.add(ajuste)

            entrega.total_items = total_items
            entrega.total_diferencias = total_diferencias
            
            db.session.commit()
            flash(f"¡Entrega mensual de inventario registrada exitosamente! ({total_items} productos verificados).", "success")
            return redirect(url_for('entrega_bp.detalle', id=entrega.id))

        except Exception as e:
            db.session.rollback()
            flash(f"Error al registrar la entrega de inventario: {str(e)}", "danger")

    # Cargar todos los productos disponibles con stock
    productos_simples = Product.query.filter(
        Product.tipo_producto != 'producto_final'
    ).order_by(Product.nombre.asc()).all()
    
    # Separar simples de los que tienen variantes
    lista_simples = [p for p in productos_simples if not p.variantes]
    lista_con_variantes = [p for p in productos_simples if p.variantes]

    return render_template(
        'entrega/nueva.html',
        meses=MESES,
        mes_actual=ahora.month,
        anio_actual=ahora.year,
        productos_simples=lista_simples,
        productos_con_variantes=lista_con_variantes
    )

@entrega_bp.route('/<int:id>', methods=['GET'])
@login_required
@admin_required
def detalle(id):
    """Ver acta detallada de la entrega mensual con comparativa y opciones de impresión/reporte."""
    entrega = DeliveryInventory.query.get_or_404(id)
    detalles = DeliveryInventoryItem.query.filter_by(delivery_id=entrega.id).order_by(DeliveryInventoryItem.nombre_producto.asc()).all()

    # Estadísticas del cierre
    sobrantes = [d for d in detalles if d.diferencia > 0]
    faltantes = [d for d in detalles if d.diferencia < 0]
    exactos = [d for d in detalles if d.diferencia == 0]

    costo_diferencia_neta = sum((d.diferencia * float(d.precio_costo or 0)) for d in detalles)

    return render_template(
        'entrega/detalle.html',
        entrega=entrega,
        detalles=detalles,
        meses=MESES,
        sobrantes=sobrantes,
        faltantes=faltantes,
        exactos=exactos,
        costo_diferencia_neta=costo_diferencia_neta
    )

@entrega_bp.route('/<int:id>/eliminar', methods=['POST'])
@login_required
@admin_required
def eliminar(id):
    """Eliminar un registro de entrega mensual."""
    entrega = DeliveryInventory.query.get_or_404(id)
    try:
        titulo = entrega.titulo
        db.session.delete(entrega)
        db.session.commit()
        flash(f"Se eliminó el acta de entrega '{titulo}'.", "success")
    except Exception as e:
        db.session.rollback()
        flash(f"Error al eliminar la entrega: {str(e)}", "danger")

    return redirect(url_for('entrega_bp.index'))
