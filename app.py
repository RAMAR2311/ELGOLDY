import os
import logging
from dotenv import load_dotenv

# Cargar variables de entorno desde el archivo .env
load_dotenv()

from flask import Flask, redirect, url_for, render_template, request, jsonify
from flask_sqlalchemy import SQLAlchemy
from flask_migrate import Migrate
from flask_login import LoginManager, current_user
from flask_wtf.csrf import CSRFProtect

# Importar la instancia de db desde models
from models import db, User

def create_app():
    app = Flask(__name__)
    
    # Configurar Logging para la aplicación
    logging.basicConfig(level=logging.INFO)
    app.logger.setLevel(logging.INFO)
    
    # Configuración estricta mediante variables de entorno
    secret_key = os.environ.get('SECRET_KEY')
    database_url = os.environ.get('DATABASE_URL')
    
    if not secret_key or not database_url:
        # Crash Early: Previene iniciar la app en producción sin configuración segura
        error_msg = "FALTAN VARIABLES DE ENTORNO CRÍTICAS: 'SECRET_KEY' o 'DATABASE_URL' no están definidas en el .env"
        app.logger.critical(error_msg)
        raise RuntimeError(error_msg)
        
    app.config['SECRET_KEY'] = secret_key
    app.config['SQLALCHEMY_DATABASE_URI'] = database_url
    
    app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
    app.config['UPLOAD_FOLDER'] = 'static/uploads'
    
    # Configuración de Pago de Servidor
    app.config['VALOR_MENSUALIDAD_SERVIDOR'] = os.environ.get('VALOR_MENSUALIDAD_SERVIDOR', '80.000')
    app.config['PIN_CONFIRMACION_SERVIDOR'] = os.environ.get('PIN_CONFIRMACION_SERVIDOR', '9876')

    # Inicializar Extensiones
    db.init_app(app)
    Migrate(app, db)
    csrf = CSRFProtect(app)
    
    login_manager = LoginManager()
    login_manager.login_view = 'auth_bp.login'
    login_manager.init_app(app)

    @login_manager.user_loader
    def load_user(user_id):
        return User.query.get(int(user_id))

    # Importar y Registrar Blueprints
    from routes.sales import sales_bp
    from routes.inventory import inventory_bp
    from routes.auth import auth_bp
    from routes.arqueo import arqueo_bp
    from routes.gastos import gastos_bp
    from routes.push import push_bp
    from routes.notifications import notifications_bp
    from routes.servidor import servidor_bp
    from routes.entrega import entrega_bp
    
    app.register_blueprint(sales_bp, url_prefix='/sales')
    app.register_blueprint(inventory_bp, url_prefix='/inventory')
    app.register_blueprint(auth_bp, url_prefix='/auth')
    app.register_blueprint(arqueo_bp, url_prefix='/arqueo')
    app.register_blueprint(gastos_bp, url_prefix='/gastos')
    app.register_blueprint(push_bp, url_prefix='/push')
    app.register_blueprint(notifications_bp, url_prefix='/notifications')
    app.register_blueprint(servidor_bp)
    app.register_blueprint(entrega_bp, url_prefix='/entrega')
    
    csrf.exempt(push_bp)
    
    # Registro de Blueprint Admin
    from routes.admin import admin_bp
    app.register_blueprint(admin_bp, url_prefix='/admin')

    # Garantizar creación de tablas pendientes en entornos de producción (Gunicorn)
    with app.app_context():
        try:
            import models
            from sqlalchemy import inspect, text
            db.create_all()
            inspector = inspect(db.engine)
            if 'arqueo_caja' in inspector.get_table_names():
                cols = {c['name'] for c in inspector.get_columns('arqueo_caja')}
                for col_name in ('stock_pan_cierre', 'stock_salchicha_cierre'):
                    if col_name not in cols:
                        db.session.execute(text(f'ALTER TABLE arqueo_caja ADD COLUMN {col_name} INTEGER'))
                db.session.commit()
        except Exception as e:
            app.logger.warning(f"Aviso al sincronizar tablas con db.create_all(): {e}")


    @app.context_processor
    def inject_pago_servidor():
        from models import ServerPayment, obtener_hora_bogota
        from itsdangerous import URLSafeTimedSerializer
        import urllib.parse

        meses_nombre = {
            1: 'Enero', 2: 'Febrero', 3: 'Marzo', 4: 'Abril',
            5: 'Mayo', 6: 'Junio', 7: 'Julio', 8: 'Agosto',
            9: 'Septiembre', 10: 'Octubre', 11: 'Noviembre', 12: 'Diciembre'
        }

        try:
            ahora = obtener_hora_bogota()
            anio_actual = ahora.year
            mes_actual = ahora.month
            dia_actual = ahora.day

            pago_existente = ServerPayment.query.filter_by(
                anio=anio_actual,
                mes=mes_actual,
                estado='pagado'
            ).first()

            serializer = URLSafeTimedSerializer(app.config['SECRET_KEY'])
            monto = app.config.get('VALOR_MENSUALIDAD_SERVIDOR', '80.000')

            dias_restantes = None
            dias_gabela = None

            if pago_existente:
                estado = 'pagado'
                target_anio = anio_actual
                target_mes = mes_actual
            else:
                # Calcular mes anterior
                if mes_actual == 1:
                    mes_anterior = 12
                    anio_anterior = anio_actual - 1
                else:
                    mes_anterior = mes_actual - 1
                    anio_anterior = anio_actual

                pago_mes_anterior = ServerPayment.query.filter_by(
                    anio=anio_anterior,
                    mes=mes_anterior,
                    estado='pagado'
                ).first()

                if not pago_mes_anterior:
                    # El mes anterior no se pagó (en mora)
                    estado = 'vencido'
                    target_anio = anio_anterior
                    target_mes = mes_anterior
                else:
                    # El mes anterior está al día; evaluar calendario del mes actual (vencimiento día 20)
                    target_anio = anio_actual
                    target_mes = mes_actual

                    if 1 <= dia_actual <= 10:
                        estado = 'al_dia'
                    elif 11 <= dia_actual <= 19:
                        estado = 'preventivo'
                        dias_restantes = 20 - dia_actual
                    elif dia_actual == 20:
                        estado = 'hoy'
                    elif 21 <= dia_actual <= 25:
                        estado = 'gabela'
                        dias_gabela = 25 - dia_actual + 1
                    else:
                        estado = 'vencido'

            token = serializer.dumps({'anio': target_anio, 'mes': target_mes}, salt='server-payment-salt')
            confirm_url = url_for('servidor_bp.confirmar_pago', token=token, _external=True)

            mes_nombre = meses_nombre.get(target_mes, str(target_mes))

            msg_texto = f"Hola, adjunto el comprobante de pago de la mensualidad del servidor Zenic (${monto} COP) para {target_anio}.\n\nPara confirmar mi pago en el sistema con 1 solo clic, toca aquí:\n{confirm_url}"
            whatsapp_url = f"https://wa.me/573115643557?text={urllib.parse.quote(msg_texto)}"

            pago_servidor = {
                'estado': estado,
                'mes_nombre': mes_nombre,
                'anio': target_anio,
                'monto': monto,
                'dias_restantes': dias_restantes,
                'dias_gabela': dias_gabela,
                'whatsapp_url': whatsapp_url,
                'nu_llave': '@QEI910',
                'nequi_num': '3505422186'
            }
        except Exception as e:
            try:
                db.session.rollback()
            except Exception:
                pass
            app.logger.error(f"Error en inject_pago_servidor: {e}")
            pago_servidor = {
                'estado': 'al_dia',
                'mes_nombre': '',
                'anio': 2026,
                'monto': '80.000',
                'dias_restantes': None,
                'dias_gabela': None,
                'whatsapp_url': '#',
                'nu_llave': '@QEI910',
                'nequi_num': '3505422186'
            }

        return dict(pago_servidor=pago_servidor)

    @app.context_processor
    def inject_cierre_pendiente():
        if not current_user.is_authenticated:
            return dict(cierre_pendiente=None)
        try:
            from services.arqueo_service import ArqueoService
            return dict(cierre_pendiente=ArqueoService.obtener_cierre_pendiente())
        except Exception:
            return dict(cierre_pendiente=None)





    @app.template_filter('cop')
    def cop_filter(value):
        if value is None:
            return "0"
        try:
            # Formateo a moneda colombiana (separador de miles con coma, como pidió el usuario)
            return "{:,.0f}".format(float(value))
        except (ValueError, TypeError):
            return value

    @app.route('/')
    def index():
        # Redirección de sesión y rol de usuario
        if not current_user.is_authenticated:
            return redirect(url_for('auth_bp.login'))
            
        if current_user.rol == 'admin':
            return redirect(url_for('admin_bp.dashboard'))
            

        # Por defecto, Vendedores van directo a Cajas
        return redirect(url_for('sales_bp.procesar_venta'))

    @app.route('/sw.js')
    def sw():
        """Sirve el Service Worker desde la raíz para que el scope cubra toda la app."""
        response = app.send_static_file('sw.js')
        response.headers['Content-Type'] = 'application/javascript'
        response.headers['Cache-Control'] = 'no-cache'
        return response

    @app.errorhandler(500)
    def handle_internal_server_error(e):
        try:
            db.session.rollback()
        except Exception:
            pass
        app.logger.error(f"Error 500 capturado globalmente: {e}", exc_info=True)
        if request.path.startswith('/sales/api/') or request.is_json:
            return jsonify({'error': 'Error interno del servidor. La transacción ha sido cancelada.'}), 500
        try:
            return render_template('errors/500.html', error_msg=str(e) if app.debug else None), 500
        except Exception as render_err:
            app.logger.error(f"Error al renderizar 500.html: {render_err}", exc_info=True)
            return """<!doctype html><html lang="es"><head><meta charset="utf-8"><title>Error - El Goldy</title><link href="https://cdn.jsdelivr.net/npm/bootstrap@5.3.2/dist/css/bootstrap.min.css" rel="stylesheet"></head><body class="bg-light d-flex align-items-center justify-content-center" style="min-height:100vh;"><div class="card p-5 text-center shadow border-0" style="max-width:500px;border-radius:20px;"><h3 class="fw-bold mb-3">Algo salió mal</h3><p class="text-muted">El sistema ha protegido tus datos. Por favor regresa al inicio.</p><a href="/" class="btn btn-warning rounded-pill fw-bold">Volver al Inicio</a></div></body></html>""", 500

    @app.errorhandler(404)
    def handle_not_found_error(e):
        if request.path.startswith('/sales/api/') or request.is_json:
            return jsonify({'error': 'Recurso no encontrado.'}), 404
        try:
            return render_template('errors/404.html'), 404
        except Exception:
            return "404 Not Found", 404

    return app

# Definición global para Gunicorn
app = create_app()

if __name__ == '__main__':
    # ---------------- LÓGICA DE INICIALIZACIÓN ----------------
    with app.app_context():
        from models import db, User
        from werkzeug.security import generate_password_hash
        
        # Aseguramos que las tablas existan sin romper migraciones
        db.create_all()
        
        # Crear la carpeta de imágenes si no existe
        os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)
        
        # Verificamos e instanciamos al Administrador si no existe
        if not User.query.filter_by(email='admin@elgoldy.com').first():
            master_admin = User(
                nombre='Administrador Principal',
                email='admin@elgoldy.com',
                password_hash=generate_password_hash('Admin123'),
                rol='admin' # Rol dictaminado por los requerimientos
            )
            db.session.add(master_admin)
            db.session.commit()
            print("[INFO] Usuario maestro 'admin@elgoldy.com' fue creado automaticamente.")
            
    port = int(os.environ.get('PORT', 5000))
    app.run(debug=True, port=port)
