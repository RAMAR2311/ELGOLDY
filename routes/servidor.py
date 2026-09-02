from flask import Blueprint, request, render_template, current_app
from itsdangerous import URLSafeTimedSerializer, BadSignature, SignatureExpired
from models import db, ServerPayment, obtener_hora_bogota

servidor_bp = Blueprint('servidor_bp', __name__)

MESES_NOMBRE = {
    1: 'Enero', 2: 'Febrero', 3: 'Marzo', 4: 'Abril',
    5: 'Mayo', 6: 'Junio', 7: 'Julio', 8: 'Agosto',
    9: 'Septiembre', 10: 'Octubre', 11: 'Noviembre', 12: 'Diciembre'
}

@servidor_bp.route('/servidor/confirmar-pago', methods=['GET', 'POST'])
def confirmar_pago():
    token = request.args.get('token') or request.form.get('token')
    
    if not token:
        return render_template('servidor/confirmar.html', error_mensaje="Falta el parámetro de token de confirmación."), 400

    serializer = URLSafeTimedSerializer(current_app.config['SECRET_KEY'])
    try:
        data = serializer.loads(token, salt='server-payment-salt')
        anio = int(data.get('anio'))
        mes = int(data.get('mes'))
    except (BadSignature, SignatureExpired, TypeError, ValueError):
        return render_template('servidor/confirmar.html', error_mensaje="El enlace o token de confirmación es inválido o ha expirado."), 400

    mes_nombre = MESES_NOMBRE.get(mes, str(mes))

    # Verificar si el pago ya fue registrado como pagado
    pago_existente = ServerPayment.query.filter_by(anio=anio, mes=mes, estado='pagado').first()
    if pago_existente:
        return render_template('servidor/confirmar.html', ya_pagado=True, anio=anio, mes=mes, mes_nombre=mes_nombre)

    error_pin = None

    if request.method == 'POST':
        pin_ingresado = request.form.get('pin', '').strip()
        pin_config = current_app.config.get('PIN_CONFIRMACION_SERVIDOR', '9876')

        if pin_ingresado == pin_config:
            # Buscar o crear registro
            pago = ServerPayment.query.filter_by(anio=anio, mes=mes).first()
            if not pago:
                pago = ServerPayment(
                    anio=anio,
                    mes=mes,
                    estado='pagado',
                    fecha_pago=obtener_hora_bogota(),
                    observacion='Confirmado vía WhatsApp / PIN Secreto'
                )
                db.session.add(pago)
            else:
                pago.estado = 'pagado'
                pago.fecha_pago = obtener_hora_bogota()
                pago.observacion = 'Confirmado vía WhatsApp / PIN Secreto'
            
            db.session.commit()
            return render_template('servidor/confirmar.html', exito=True, anio=anio, mes=mes, mes_nombre=mes_nombre)
        else:
            error_pin = "🚨 PIN de confirmación incorrecto. Inténtalo nuevamente."

    return render_template(
        'servidor/confirmar.html',
        token=token,
        anio=anio,
        mes=mes,
        mes_nombre=mes_nombre,
        error_pin=error_pin
    )
