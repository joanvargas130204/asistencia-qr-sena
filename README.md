# Sistema de Control de Asistencia QR · SENA

Aplicación web para registrar la asistencia presencial en ambientes de formación del **SENA – Regional Huila** y detectar
tempranamente la deserción. El instructor proyecta un **QR dinámico firmado con HMAC‑SHA256 que cambia cada 30 s**;
el aprendiz lo escanea desde el celular y su asistencia queda registrada. Al cerrar la sesión, las inasistencias se
consolidan automáticamente y se generan **alertas de deserción** (RN‑07).

## Ejecutar en 1 minuto (sin instalar ni configurar base de datos)

```bash
pip install -r requirements.txt
python app.py            # http://localhost:5000
```

Sin variables `MYSQL_*` el sistema crea una base **SQLite local** (`instance/asistencia.sqlite3`) con datos de demostración
(1 admin, 2 instructores, 1 ficha, 11 aprendices y 8 sesiones de historial).

| Rol | Documento | Contraseña | Entra a |
|---|---|---|---|
| Administrador | `1075000001` | `sena2026` | `/admin/panel` |
| Instructor | `1075000002` | `sena2026` | `/instructor/sesion` |
| Aprendiz | `1075342198` | `sena2026` | `/aprendiz/historial` |

> Flujo de demo: entra como instructor → *Iniciar sesión de asistencia* → abre en el celular (o en otra ventana) el enlace
> del QR → registra con una cédula → mira la lista en vivo → *Cerrar ventana* → revisa *Alertas* e *Historial*.
> Los aprendices **no necesitan cuenta** para registrar asistencia.

## Producción (TiDB Cloud / MySQL + Render)

1. Copia `.env.example` a `.env` y define `SECRET_KEY`, `QR_HMAC_SECRET` y las variables `MYSQL_*`.
2. `python init_db.py` crea el esquema y los datos iniciales en MySQL/TiDB.
3. `gunicorn app:app` (ya incluido `Procfile`). Detrás de un proxy activa `TRUST_PROXY=True`, y con HTTPS `SESSION_COOKIE_SECURE=True`.
4. Chequeo de salud: `GET /salud`.

## Pruebas

```bash
pip install -r requirements-dev.txt && playwright install chromium
python -m pytest tests -q            # 26 pruebas de API, reglas de negocio y seguridad
python tests/e2e_navegador.py        # 27 pasos en un navegador real (Chromium) + capturas
```

## Seguridad implementada

- QR con HMAC‑SHA256, ventana de 30 s (+1 de tolerancia), comparación en tiempo constante.
- Protección **CSRF** en todos los POST, cabeceras de seguridad, cookies `HttpOnly`/`SameSite`.
- Contraseñas con hash (scrypt/werkzeug), sesión regenerada al entrar, **límite de intentos** en login y registro.
- Cédulas de instructores/administradores no pueden usarse para registrar asistencia; registrar asistencia **no inicia sesión**.
- Un instructor solo corrige registros y atiende alertas de sus propias sesiones/fichas; entradas validadas por lista blanca.
- Escape de HTML en la lista en vivo (XSS), neutralización de fórmulas en el Excel exportado, sin *open redirect*.
- `X-Forwarded-For` ya no se acepta del cliente (anulaba la validación de subred).

## Documentación

Documentos de ingeniería en [`docs/`](./docs/) (00 gobierno · 01 contexto · 02 dominio · 03 producto · 04 requisitos · 05 arquitectura · 06 datos).

## Ver la página en línea (GitHub Codespaces)

1. En GitHub abre el repositorio, pulsa **Code → Codespaces → Create codespace on main**.
2. Espera 1–2 minutos: se instala todo y la aplicación arranca sola.
3. Se abre una pestaña con la página (o abre la pestaña **Ports** y pulsa el enlace del puerto 5000).
4. Ingresa con `1075000002` / `sena2026` (instructor).
