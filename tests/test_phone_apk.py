"""El puente sirve el APK desde una ruta que ya no está clavada al usuario."""
import importlib
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent


def _puente():
    if str(BASE) not in sys.path:
        sys.path.insert(0, str(BASE))
    return importlib.import_module("phone_bridge")


def test_la_variable_de_entorno_manda(tmp_path, monkeypatch):
    apk = tmp_path / "otro.apk"
    apk.write_bytes(b"apk")
    monkeypatch.setenv("NOVA_PHONE_APK", str(apk))
    assert _puente()._ruta_apk() == apk


def test_una_ruta_que_no_existe_no_rompe(tmp_path, monkeypatch):
    monkeypatch.setenv("NOVA_PHONE_APK", str(tmp_path / "no-esta.apk"))
    # Si cae a las rutas por defecto devuelve una existente o None: nunca lanza.
    r = _puente()._ruta_apk()
    assert r is None or r.is_file()


def test_se_busca_dentro_del_repositorio(tmp_path, monkeypatch):
    monkeypatch.delenv("NOVA_PHONE_APK", raising=False)
    pb = _puente()
    monkeypatch.setattr(pb, "BASE", tmp_path)
    monkeypatch.setattr(pb.Path, "home", classmethod(lambda cls: tmp_path / "vacio"))
    rel = Path("nova-phone/app/build/outputs/apk/debug/app-debug.apk")
    assert pb._ruta_apk() is None
    (tmp_path / rel).parent.mkdir(parents=True)
    (tmp_path / rel).write_bytes(b"apk")
    assert pb._ruta_apk() == tmp_path / rel
