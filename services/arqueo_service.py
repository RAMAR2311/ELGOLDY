from datetime import datetime, date, time, timedelta
from decimal import Decimal, InvalidOperation
from models import db, Sale, SaleDetail, Expense, ArqueoCaja, Product, Receta, StockAdjustment, obtener_hora_bogota

def _to_decimal(val, default='0.0'):
    if val is None or val == '':
        return Decimal(str(default))
    try:
        return Decimal(str(val))
    except (InvalidOperation, ValueError, TypeError):
        return Decimal(str(default))

class ArqueoService:
    @staticmethod
    def calcular_totales_dia(ventas_del_dia):
        """Calcula los totales de efectivo y transferencias del día.
        Usa SalePayment si está disponible, de lo contrario usa metodo_pago legacy."""
        total_efectivo = Decimal('0')
        total_transferencia = Decimal('0')
        
        for v in ventas_del_dia or []:
            if getattr(v, 'pagos', None):  # Ventas nuevas con tabla sale_payments
                for pago in v.pagos:
                    monto = _to_decimal(getattr(pago, 'monto', 0))
                    if getattr(pago, 'metodo_pago', None) == 'efectivo':
                        total_efectivo += monto
                    else:  # nequi, bancolombia, daviplata, transferencia
                        total_transferencia += monto
            else:  # Retrocompatibilidad con ventas antiguas
                monto = _to_decimal(getattr(v, 'monto_total', 0))
                metodo = getattr(v, 'metodo_pago', None)
                if metodo == 'efectivo':
                    total_efectivo += monto
                elif metodo in ['transferencia', 'nequi', 'bancolombia', 'daviplata']:
                    total_transferencia += monto
        
        return total_efectivo, total_transferencia

    @staticmethod
    def obtener_resumen_productos(ventas_del_dia):
        resumen_ventas_productos = {}
        for v in ventas_del_dia or []:
            for detalle in getattr(v, 'detalles', []) or []:
                nombre = detalle.producto.nombre if (detalle.producto and detalle.producto.nombre) else "Producto Eliminado"
                if getattr(detalle, 'variante', None) and getattr(detalle.variante, 'nombre_variante', None):
                    nombre = f"{nombre} ({detalle.variante.nombre_variante})"
                
                if nombre not in resumen_ventas_productos:
                    resumen_ventas_productos[nombre] = 0
                cant = getattr(detalle, 'cantidad_vendida', 0) or 0
                resumen_ventas_productos[nombre] += cant
        return resumen_ventas_productos

    @staticmethod
    def calcular_gastos_automaticos(fecha_seleccionada):
        try:
            gastos_diarios_registros = Expense.query.filter(
                db.func.date(Expense.fecha_gasto) == fecha_seleccionada,
                Expense.metodo_pago == 'efectivo'
            ).all()
            return sum(_to_decimal(g.monto) for g in gastos_diarios_registros)
        except Exception:
            return Decimal('0.0')

    @staticmethod
    def calcular_gastos_externos(fecha_seleccionada):
        try:
            gastos_externos_registros = Expense.query.filter(
                db.func.date(Expense.fecha_gasto) == fecha_seleccionada,
                Expense.categoria == 'Pago Prod. Externo'
            ).all()
            return sum(_to_decimal(g.monto) for g in gastos_externos_registros)
        except Exception:
            return Decimal('0.0')

    @staticmethod
    def obtener_base_sugerida(fecha_seleccionada):
        base_sugerida = Decimal('0.0')
        try:
            ultimo_arqueo = ArqueoCaja.query.filter(
                ArqueoCaja.fecha_arqueo < fecha_seleccionada
            ).order_by(ArqueoCaja.fecha_arqueo.desc()).first()
            if ultimo_arqueo:
                base_sugerida = (
                    _to_decimal(ultimo_arqueo.base_inicial) +
                    _to_decimal(ultimo_arqueo.total_efectivo_sistema) -
                    _to_decimal(ultimo_arqueo.gastos_del_dia) -
                    _to_decimal(ultimo_arqueo.retiro_grueso)
                )
        except Exception:
            base_sugerida = Decimal('0.0')
        return base_sugerida

    @staticmethod
    def obtener_insumos_clave():
        producto_pan = Product.query.filter(
            Product.nombre.ilike('%pan%'),
            Product.tipo_producto == 'insumo'
        ).first() or Product.query.filter(Product.nombre.ilike('%pan%')).first()

        producto_salchicha = Product.query.filter(
            Product.nombre.ilike('%salchicha%'),
            Product.tipo_producto == 'insumo'
        ).first() or Product.query.filter(Product.nombre.ilike('%salchicha%')).first()

        return producto_pan, producto_salchicha

    @staticmethod
    def estimar_stock_a_fecha(producto, fecha_objetivo, fecha_hoy):
        """Reconstruye el stock de un insumo al cierre (23:59:59) de fecha_objetivo
        a partir del stock actual, revirtiendo ventas y ajustes posteriores."""
        if not producto:
            return 0
        stock_actual = producto.total_stock if producto.total_stock is not None else 0
        if fecha_objetivo >= fecha_hoy:
            return stock_actual

        fecha_corte = datetime.combine(fecha_objetivo, time(23, 59, 59))
        consumo_posterior = Decimal('0')

        try:
            # 1. Ventas directas del producto posteriores al corte
            ventas_directas = SaleDetail.query.join(Sale).filter(
                Sale.fecha_venta > fecha_corte,
                SaleDetail.product_id == producto.id
            ).all()
            for det in ventas_directas:
                consumo_posterior += _to_decimal(det.cantidad_vendida, '0')

            # 2. Ventas de productos finales cuya receta consume este insumo
            recetas = Receta.query.filter_by(insumo_id=producto.id).all()
            if recetas:
                req_por_producto = {}
                for rec in recetas:
                    pid = rec.producto_final_id
                    req_por_producto[pid] = req_por_producto.get(pid, Decimal('0')) + _to_decimal(rec.cantidad_requerida, '0')

                ventas_receta = SaleDetail.query.join(Sale).filter(
                    Sale.fecha_venta > fecha_corte,
                    SaleDetail.product_id.in_(list(req_por_producto.keys()))
                ).all()
                for det in ventas_receta:
                    cant_vendida = _to_decimal(det.cantidad_vendida, '0')
                    consumo_posterior += req_por_producto.get(det.product_id, Decimal('0')) * cant_vendida

            # 3. Ajustes manuales / entregas posteriores al corte
            ajustes_post = StockAdjustment.query.filter(
                StockAdjustment.product_id == producto.id,
                StockAdjustment.fecha_ajuste > fecha_corte
            ).all()
            delta_ajustes = sum(
                (_to_decimal(a.stock_nuevo, '0') - _to_decimal(a.stock_anterior, '0'))
                for a in ajustes_post
            )

            estimado = Decimal(stock_actual) + consumo_posterior - Decimal(delta_ajustes)
            return max(0, int(round(estimado)))
        except Exception:
            return stock_actual

    @staticmethod
    def obtener_cierre_pendiente(dias_revision=7):
        """Retorna info de la(s) caja(s) pendiente(s) de cierre en días anteriores recientes,
        o None si no hay cierres pendientes."""
        try:
            fecha_hoy = obtener_hora_bogota().date()
            fecha_limite = fecha_hoy - timedelta(days=dias_revision)
            inicio_limite = datetime.combine(fecha_limite, time.min)
            inicio_hoy = datetime.combine(fecha_hoy, time.min)

            def _to_date(val):
                if isinstance(val, datetime):
                    return val.date()
                if isinstance(val, date):
                    return val
                return datetime.strptime(str(val), '%Y-%m-%d').date()

            fechas_ventas = db.session.query(db.func.date(Sale.fecha_venta)).filter(
                Sale.fecha_venta >= inicio_limite,
                Sale.fecha_venta < inicio_hoy
            ).distinct().all()

            fechas_gastos = db.session.query(db.func.date(Expense.fecha_gasto)).filter(
                Expense.fecha_gasto >= inicio_limite,
                Expense.fecha_gasto < inicio_hoy,
                Expense.metodo_pago == 'efectivo'
            ).distinct().all()

            fechas_actividad = set()
            for (f_val,) in fechas_ventas + fechas_gastos:
                if f_val is not None:
                    fechas_actividad.add(_to_date(f_val))

            if not fechas_actividad:
                return None

            cerradas = {
                a.fecha_arqueo
                for a in ArqueoCaja.query.filter(
                    ArqueoCaja.fecha_arqueo >= fecha_limite,
                    ArqueoCaja.fecha_arqueo < fecha_hoy
                ).all()
            }

            pendientes = sorted(f for f in fechas_actividad if f not in cerradas)
            if not pendientes:
                return None

            return {
                'fecha': pendientes[0],
                'fecha_str': pendientes[0].strftime('%Y-%m-%d'),
                'fechas': [f.strftime('%Y-%m-%d') for f in pendientes],
                'total_pendientes': len(pendientes),
            }
        except Exception:
            return None

