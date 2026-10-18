from decimal import Decimal, InvalidOperation
from models import db, Sale, Expense, ArqueoCaja, Product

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

