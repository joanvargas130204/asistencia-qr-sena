"""Fixtures compartidas: base SQLite temporal limpia + app Flask aislada por prueba."""
import os
import re
import sys
import tempfile

import pytest

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, RAIZ)


@pytest.fixture()
def app(monkeypatch):
    tmp = tempfile.mkdtemp()
    monkeypatch.setenv('DB_BACKEND', 'sqlite')
    monkeypatch.setenv('SQLITE_PATH', os.path.join(tmp, 'test.sqlite3'))
    monkeypatch.setenv('SERVER_PUBLIC_URL', 'http://testserver')
    import models.db as db
    db._sqlite_listo = False
    from controllers import seguridad
    seguridad.reiniciar_limites()
    from app import crear_app
    return crear_app({'TESTING': True})


class Cliente:
    """Cliente de pruebas que maneja el token CSRF como lo haría el navegador."""

    def __init__(self, app):
        self.c = app.test_client()

    def token(self, ruta='/login'):
        html = self.c.get(ruta).get_data(as_text=True)
        return re.search(r'csrf-token" content="([^"]+)"', html).group(1)

    def login(self, doc, pwd='sena2026'):
        return self.c.post('/login', data={'documento': doc, 'password': pwd, 'csrf_token': self.token()})

    def post(self, ruta, data=None, **kw):
        data = dict(data or {})
        data.setdefault('csrf_token', self.token('/login') if 'user_id' not in self._sess() else self._sess().get('_csrf'))
        return self.c.post(ruta, data=data, **kw)

    def _sess(self):
        with self.c.session_transaction() as s:
            return dict(s)

    def post_json(self, ruta, payload):
        t = self._sess().get('_csrf') or self.token('/aprendiz/escanear')
        return self.c.post(ruta, json=payload, headers={'X-CSRF-Token': t})


@pytest.fixture()
def cliente(app):
    return Cliente(app)
