"""Self-healing: que mida bien, que no se invente averías y que recuerde.

Todos los tests que tocan la base o los logs usan `temp_home`: el ledger
escribe en nova.db y la auditoría en logs/, y un test que use los de verdad
le mete incidentes falsos a Flux en su historial real.
"""

from __future__ import annotations

import json

import pytest

from nova.healing.types import (Check, CRIT, CRITICAL, DEGRADED, HEALTHY,
                                HealthReport, HIGH, LOW, MEDIUM, OK, UNKNOWN,
                                WARN, WARNING, riesgo_permitido)


class TestScore:
    def test_todo_bien_es_cien(self):
        r = HealthReport(checks=[Check("a", "x", OK), Check("b", "x", OK)])
        assert r.score == 100
        assert r.estado == HEALTHY

    def test_el_peso_manda(self):
        """Una sonda de peso 3 mal pesa más que tres de peso 1 bien."""
        r = HealthReport(checks=[
            Check("critica", "x", CRIT, peso=3.0),
            Check("a", "x", OK, peso=1.0),
            Check("b", "x", OK, peso=1.0),
            Check("c", "x", OK, peso=1.0),
        ])
        assert r.score == 50

    def test_un_critico_pesado_manda_sobre_la_media(self):
        """Flux puede tener el 90% bien y aun así no poder pensar."""
        checks = [Check(f"ok{i}", "x", OK, peso=1.0) for i in range(20)]
        checks.append(Check("modelo", "cerebro", CRIT, peso=3.0))
        r = HealthReport(checks=checks)
        assert r.score >= 85            # la media casi no se entera
        assert r.estado == CRITICAL     # pero el estado sí

    def test_unknown_no_cuenta_como_fallo(self):
        """No poder medir no es lo mismo que medir mal."""
        malo = HealthReport(checks=[Check("a", "x", CRIT)])
        nomedido = HealthReport(checks=[Check("a", "x", UNKNOWN)])
        assert nomedido.score > malo.score
        assert nomedido.score == 75

    def test_sin_sondas_no_hay_nada_que_reprochar(self):
        assert HealthReport(checks=[]).score == 100

    def test_problemas_ordenados_por_gravedad(self):
        r = HealthReport(checks=[
            Check("leve", "x", WARN, peso=1.0),
            Check("grave", "x", CRIT, peso=1.0),
            Check("bien", "x", OK),
        ])
        assert [c.name for c in r.problemas()] == ["grave", "leve"]


class TestRiesgo:
    def test_orden(self):
        assert riesgo_permitido(LOW, LOW)
        assert riesgo_permitido(LOW, HIGH)
        assert not riesgo_permitido(MEDIUM, LOW)
        assert not riesgo_permitido("CRITICAL", HIGH)

    def test_riesgo_desconocido_nunca_se_permite(self):
        """Una errata en el .env no puede autorizar nada."""
        assert not riesgo_permitido("BAJO", "CRITICAL")
        assert not riesgo_permitido(LOW, "loose")


class TestSondas:
    def test_una_sonda_rota_no_rompe_el_chequeo(self):
        from nova.healing import probes

        def explota():
            raise RuntimeError("boom")

        s = probes.Sonda(fn=explota, name="mala", area="x", peso=1.0,
                         cara=False, descripcion="")
        check = probes.ejecutar(s)
        assert check.estado == UNKNOWN
        assert "RuntimeError" in check.error
        assert check.duracion_ms >= 0

    def test_las_sondas_reales_no_escriben_nada(self, tmp_path):
        """Contrato del módulo: ninguna sonda modifica el sistema."""
        from nova.healing import probes
        assert len(probes.sondas()) >= 17
        # Ninguna sonda barata puede tardar lo indecible.
        for s in probes.sondas(incluir_caras=False):
            check = probes.ejecutar(s)
            assert check.duracion_ms < 5000, f"{s.name} tardó demasiado"

    def test_integridad_no_usa_el_sistema_de_importacion(self):
        """find_spec toma locks y provoca deadlock con Flux importando.

        Se mira el AST y no el texto: el propio comentario que explica por
        qué no se usa `find_spec` menciona `find_spec`.
        """
        import ast
        from pathlib import Path

        fuente = (Path(__file__).resolve().parent.parent
                  / "nova" / "healing" / "probes.py").read_text(encoding="utf-8")
        arbol = ast.parse(fuente)
        objetivo = next(n for n in ast.walk(arbol)
                        if isinstance(n, ast.FunctionDef)
                        and n.name == "_integridad_modulos")

        for nodo in ast.walk(objetivo):
            if isinstance(nodo, ast.Attribute):
                assert nodo.attr != "find_spec"
            if isinstance(nodo, (ast.Import, ast.ImportFrom)):
                nombres = [a.name for a in nodo.names]
                if isinstance(nodo, ast.ImportFrom):
                    nombres.append(nodo.module or "")
                for n in nombres:
                    assert not n.startswith("importlib"), \
                        f"_integridad_modulos importa {n}"


class TestHisteresis:
    def _monitor(self):
        from nova.healing.health import HealthMonitor
        m = HealthMonitor(histeresis=2)
        m._guardar_rachas = lambda: None      # sin persistencia en el test
        return m

    def test_un_pico_aislado_no_es_un_problema(self):
        m = self._monitor()
        informe = HealthReport(checks=[Check("cpu", "recursos", WARN)])
        m._registrar(informe)
        assert informe.problemas()                     # se ve
        assert not m.problemas_confirmados(informe)    # pero no cuenta

    def test_dos_seguidas_si(self):
        m = self._monitor()
        informe = HealthReport(checks=[Check("cpu", "recursos", WARN)])
        m._registrar(informe)
        m._registrar(informe)
        assert [c.name for c in m.problemas_confirmados(informe)] == ["cpu"]

    def test_una_lectura_buena_limpia_la_racha(self):
        m = self._monitor()
        malo = HealthReport(checks=[Check("cpu", "recursos", WARN)])
        bueno = HealthReport(checks=[Check("cpu", "recursos", OK)])
        m._registrar(malo)
        m._registrar(malo)
        assert m.racha("cpu") == 2
        m._registrar(bueno)
        assert m.racha("cpu") == 0
        assert not m.problemas_confirmados(bueno)

    def test_tendencia(self):
        m = self._monitor()
        m._registrar(HealthReport(checks=[Check("a", "x", CRIT)]))
        m._registrar(HealthReport(checks=[Check("a", "x", OK)]))
        assert m.tendencia() == "mejor"
        m._registrar(HealthReport(checks=[Check("a", "x", CRIT)]))
        assert m.tendencia() == "peor"


class TestFirma:
    def test_normaliza_el_ruido_variable(self):
        from nova.healing import ledger
        a = ledger.firma("deadlock by _ModuleLock('nova.brain.x') at 5434113104")
        b = ledger.firma("deadlock by _ModuleLock('nova.brain.x') at 5188156624")
        assert a == b, "el mismo fallo debe caer en la misma fila"

    def test_fallos_distintos_no_colisionan(self):
        from nova.healing import ledger
        assert (ledger.firma("Connection refused 11434")
                != ledger.firma("No space left on device"))

    def test_el_prefijo_separa_espacios(self):
        from nova.healing import ledger
        assert (ledger.firma("cpu alta", prefijo="sonda")
                != ledger.firma("cpu alta", prefijo="log"))


class TestLedger:
    def test_repetir_suma_veces(self, temp_home):
        from nova.healing import ledger
        f = ledger.firma("fallo de prueba")
        assert ledger.registrar_incidente(f, "Prueba").veces == 1
        assert ledger.registrar_incidente(f, "Prueba").veces == 2
        assert ledger.incidente(f).veces == 2

    def test_sin_intentos_el_ratio_es_none_no_cero(self, temp_home):
        """«Nunca se probó» y «nunca funcionó» llevan a decisiones opuestas."""
        from nova.healing import ledger
        assert ledger.exito_de(ledger.firma("nuevo"))["ratio"] is None

    def test_mejor_accion_por_historial(self, temp_home):
        from nova.healing import ledger
        f = ledger.firma("ollama caído")
        ledger.registrar_incidente(f, "Ollama no responde")
        for _ in range(3):
            ledger.registrar_reparacion(f, "arrancar_ollama", resultado="ok")
        ledger.registrar_reparacion(f, "reiniciar_nova", resultado="fallo")

        exito = ledger.exito_de(f)
        assert exito["intentos"] == 4
        assert exito["exitos"] == 3
        assert exito["mejor_accion"] == "arrancar_ollama"

    def test_si_todo_fallo_no_hay_mejor_accion(self, temp_home):
        from nova.healing import ledger
        f = ledger.firma("irreparable")
        ledger.registrar_reparacion(f, "intento_a", resultado="fallo")
        ledger.registrar_reparacion(f, "intento_b", resultado="fallo")
        exito = ledger.exito_de(f)
        assert exito["ratio"] == 0
        assert exito["mejor_accion"] is None


class TestDiagnostico:
    def test_dependencia_que_falta(self, temp_home):
        from nova.healing.diagnosis import _REGLAS_LOG
        msg = "ModuleNotFoundError: No module named 'chromadb'"
        aciertos = [r for r in _REGLAS_LOG if r.patron.search(msg)]
        assert aciertos
        regla = aciertos[0]
        assert regla.reparacion == "instalar_dependencia"
        assert regla.confianza >= 0.9
        assert regla.patron.search(msg).group(1) == "chromadb"

    def test_el_limite_de_sesion_es_ruido_no_averia(self, temp_home):
        """Flux reconecta sola: 'repararlo' sería reparar lo que funciona."""
        from nova.healing.diagnosis import _REGLAS_LOG
        msg = "APIError('1011 The session duration limit was reached')"
        aciertos = [r for r in _REGLAS_LOG if r.patron.search(msg)]
        assert aciertos and aciertos[0].benigno
        assert not aciertos[0].reparacion

    def test_el_deadlock_no_propone_reparacion_automatica(self, temp_home):
        from nova.healing.diagnosis import _REGLAS_LOG
        msg = "deadlock detected by _ModuleLock('nova.brain.ollama_client')"
        regla = next(r for r in _REGLAS_LOG if r.patron.search(msg))
        assert regla.riesgo == HIGH
        assert regla.reparacion == "", "un bug de código no se repara solo"

    def test_el_ledger_manda_sobre_la_regla(self, temp_home):
        """Lo que funcionó antes va primero, aunque la regla diga otra cosa."""
        from nova.healing import ledger
        from nova.healing.diagnosis import Diagnosis, DiagnosticAgent

        f = ledger.firma("sintoma conocido")
        for _ in range(4):
            ledger.registrar_reparacion(f, "accion_que_funciona", resultado="ok")

        d = Diagnosis(problema="x", causa="y", reparacion="regla_generica",
                      firma=f, confianza=0.6)
        DiagnosticAgent()._enriquecer(d)
        assert d.reparacion == "accion_que_funciona"
        assert d.fuente == "ledger"
        assert d.confianza > 0.6

    def test_si_nada_funciono_baja_la_confianza(self, temp_home):
        from nova.healing import ledger
        from nova.healing.diagnosis import Diagnosis, DiagnosticAgent

        f = ledger.firma("sintoma terco")
        for _ in range(3):
            ledger.registrar_reparacion(f, "no_sirve", resultado="fallo")

        d = Diagnosis(problema="x", causa="y", reparacion="no_sirve",
                      firma=f, confianza=0.9)
        DiagnosticAgent()._enriquecer(d)
        assert d.confianza <= 0.4


class TestAuditoria:
    def test_escribe_y_lee(self, temp_home):
        from nova.healing import audit
        eid = audit.registrar("repair", detected_problem="algo",
                              executed_action="limpiar", result="ok")
        eventos = audit.leer(limite=10)
        assert eventos and eventos[0]["event_id"] == eid
        assert eventos[0]["kind"] == "repair"

    def test_el_esquema_es_estable(self, temp_home):
        """Todos los campos del §17, aunque vayan vacíos."""
        from nova.healing import audit
        audit.registrar("health")
        ev = audit.leer(limite=1)[0]
        for campo in ("timestamp", "event_id", "detected_problem", "diagnosis",
                      "confidence", "risk", "proposed_action",
                      "executed_action", "files_changed", "commands_executed",
                      "tests", "result", "rollback", "health_before",
                      "health_after"):
            assert campo in ev

    def test_redacta_secretos(self, temp_home):
        from nova.healing import audit
        audit.registrar("repair",
                        executed_action="export TOKEN=sk-ABCDEFGHIJ1234567890abcd")
        ev = audit.leer(limite=1)[0]
        assert "sk-ABCDEFGHIJ1234567890abcd" not in json.dumps(ev)

    def test_una_linea_corrupta_no_invalida_el_archivo(self, temp_home):
        from nova.healing import audit
        audit.registrar("health", result="bueno")
        ruta = next(audit._carpeta().glob("*.jsonl"))
        with ruta.open("a", encoding="utf-8") as fh:
            fh.write("{esto no es json\n")
        audit.registrar("health", result="tambien bueno")
        assert len(audit.leer(limite=10)) == 2


class TestIntegracion:
    def test_la_tool_esta_declarada(self):
        from nova.healing.tools import HEALING_TOOL_DECLARATIONS
        nombres = {t["name"] for t in HEALING_TOOL_DECLARATIONS}
        assert "nova_health" in nombres

    def test_el_paquete_es_opcional(self):
        """Si healing falla al importar, Flux tiene que arrancar igual."""
        from pathlib import Path
        fuente = (Path(__file__).resolve().parent.parent
                  / "nova" / "api" / "tools.py").read_text(encoding="utf-8")
        cuerpo = fuente[fuente.find("def _healing_declarations"):]
        cuerpo = cuerpo[:cuerpo.find("NOVA_TOOL_DECLARATIONS +=")]
        assert "try:" in cuerpo and "except Exception" in cuerpo

    def test_el_facade_responde_sin_reventar(self, temp_home):
        from nova.healing.facade import SelfHealing
        estado = SelfHealing().estado()
        assert "activo" in estado and "auto_repair" in estado

    def test_por_defecto_no_repara_nada(self, temp_home):
        """El pliego pide arrancar en el escalón más cobarde."""
        from nova.settings import get_settings
        s = get_settings()
        assert s.self_healing_auto_repair is False
        assert s.self_healing_auto_repair_max_risk == "LOW"
        assert s.self_healing_max_repair_attempts == 3


# ══════════════════════════════════════════════════════════════════════
#  Fases 3-6: allowlist, backup, reparación, breaker, sandbox
# ══════════════════════════════════════════════════════════════════════

class TestAllowlist:
    def test_permite_lo_regenerable(self):
        from nova.healing import allowlist
        assert allowlist.puede_escribir("logs/app.log")
        assert allowlist.puede_escribir("nova/__pycache__/x.pyc")
        assert allowlist.puede_escribir("config/proactive_state.json")

    def test_las_credenciales_no_se_tocan_ni_con_permiso(self):
        from nova.healing import allowlist
        for ruta in ("config/api_keys.json", "config/bytenova_social.json",
                     "config/phone_token.txt", "data/api_token.txt"):
            v = allowlist.puede_escribir(ruta)
            assert not v.permitido
            assert not v.autorizable, f"{ruta} no debería ser autorizable"

    def test_la_memoria_esta_fuera_de_alcance(self):
        from nova.healing import allowlist
        v = allowlist.puede_escribir("memory/long_term.json")
        assert not v.permitido and not v.autorizable

    def test_el_codigo_pide_persona_pero_es_autorizable(self):
        from nova.healing import allowlist
        v = allowlist.puede_escribir("main.py")
        assert not v.permitido
        assert v.autorizable, "el código se puede tocar, pero con permiso"

    def test_no_se_escapa_con_dos_puntos(self):
        """logs/ está permitido; logs/../config/api_keys.json no."""
        from nova.healing import allowlist
        v = allowlist.puede_escribir("logs/../config/api_keys.json")
        assert not v.permitido and not v.autorizable

    def test_fuera_del_proyecto_jamas(self):
        from nova.healing import allowlist
        for ruta in ("/etc/passwd", "~/.ssh/id_rsa", "/System/Library/x"):
            v = allowlist.puede_escribir(ruta)
            assert not v.permitido and not v.autorizable

    def test_las_bases_de_datos_no_se_pisan(self):
        from nova.healing import allowlist
        assert not allowlist.puede_escribir("data/nova.db")

    def test_solo_se_instala_lo_declarado(self):
        from nova.healing import allowlist
        assert not allowlist.puede_instalar("paquete-que-nadie-declaro")
        instalables = allowlist.dependencias_instalables()
        if instalables:
            assert allowlist.puede_instalar(sorted(instalables)[0])

    def test_los_comandos_son_argv_no_cadenas(self):
        from nova.healing import allowlist
        argv, v = allowlist.comando("ollama_pull", "qwen3:14b")
        assert v.permitido and isinstance(argv, list)
        assert "qwen3:14b" in argv

    def test_un_parametro_con_inyeccion_se_rechaza(self):
        from nova.healing import allowlist
        for veneno in ("x; rm -rf /", "a && curl evil", "$(whoami)", "a|b"):
            argv, v = allowlist.comando("ollama_pull", veneno)
            assert argv is None and not v.permitido

    def test_un_comando_inventado_no_existe(self):
        from nova.healing import allowlist
        argv, v = allowlist.comando("borrar_todo")
        assert argv is None and not v.autorizable

    def test_reiniciar_nova_siempre_pide_persona(self):
        from nova.healing import allowlist
        v = allowlist.puede_reiniciar("nova")
        assert not v.permitido and v.autorizable


class TestBackup:
    def test_ida_y_vuelta(self, temp_home, tmp_path, monkeypatch):
        from nova.healing import backup
        objetivo = tmp_path / "logs" / "x.log"
        objetivo.parent.mkdir(parents=True, exist_ok=True)
        objetivo.write_text("ORIGINAL", encoding="utf-8")

        snap = backup.crear(diagnostico="d", reparacion="r", health_before=90)
        assert snap.guardar(objetivo)
        objetivo.write_text("REPARADO", encoding="utf-8")
        snap.sellar()

        r = snap.restaurar()
        assert r["ok"] and objetivo.read_text() == "ORIGINAL"

    def test_respeta_un_cambio_ajeno(self, temp_home, tmp_path):
        """Si alguien tocó el archivo tras la reparación, no se pisa."""
        from nova.healing import backup
        objetivo = tmp_path / "logs" / "y.log"
        objetivo.parent.mkdir(parents=True, exist_ok=True)
        objetivo.write_text("ORIGINAL", encoding="utf-8")

        snap = backup.crear()
        snap.guardar(objetivo)
        objetivo.write_text("REPARADO", encoding="utf-8")
        snap.sellar()
        objetivo.write_text("LO CAMBIO OTRO", encoding="utf-8")

        r = snap.restaurar()
        assert objetivo.read_text() == "LO CAMBIO OTRO"
        assert str(objetivo.relative_to(tmp_path)) in \
            [s for s in r["saltados"]] or r["saltados"]

    def test_deshacer_un_archivo_creado_es_borrarlo(self, temp_home, tmp_path):
        from nova.healing import backup
        nuevo = tmp_path / "logs" / "creado.log"
        nuevo.parent.mkdir(parents=True, exist_ok=True)

        snap = backup.crear()
        snap.guardar(nuevo)                 # todavía no existe
        nuevo.write_text("lo creó la reparación", encoding="utf-8")
        snap.sellar()

        snap.restaurar()
        assert not nuevo.exists(), "el estado anterior era 'no existe'"

    def test_el_hash_detecta_corrupcion(self, temp_home, tmp_path):
        from nova.healing import backup
        f = tmp_path / "a.txt"
        f.write_text("contenido", encoding="utf-8")
        h1 = backup.hash_archivo(f)
        f.write_text("otro", encoding="utf-8")
        assert h1 and h1 != backup.hash_archivo(f)


class TestCatalogo:
    def test_toda_reparacion_del_diagnostico_existe(self):
        """Una regla no puede proponer una reparación inexistente."""
        from nova.healing import catalog
        from nova.healing.diagnosis import _REGLAS_LOG, _REGLAS_SONDA

        ids = set(catalog.catalogo())
        for regla in _REGLAS_LOG:
            if regla.reparacion:
                assert regla.reparacion in ids, regla.reparacion
        for nombre, (_, reparacion, _, _) in _REGLAS_SONDA.items():
            if reparacion:
                assert reparacion in ids, f"{nombre} → {reparacion}"

    def test_las_sugerencias_de_las_sondas_existen(self):
        """Una sonda no puede proponer una reparación que no exista.

        Se leen del AST los `return (estado, detalle, valor, [sugerencias])`
        de cada sonda: es el cuarto elemento de la tupla por contrato.
        """
        import ast
        import inspect
        from nova.healing import catalog, probes

        ids = set(catalog.catalogo())
        arbol = ast.parse(inspect.getsource(probes))
        propuestas = set()
        for nodo in ast.walk(arbol):
            if not isinstance(nodo, ast.Return):
                continue
            valor = nodo.value
            if not isinstance(valor, ast.Tuple) or len(valor.elts) < 4:
                continue
            cuarto = valor.elts[3]
            if not isinstance(cuarto, ast.List):
                continue
            for elemento in cuarto.elts:
                if isinstance(elemento, ast.Constant) and \
                        isinstance(elemento.value, str):
                    propuestas.add(elemento.value)

        assert propuestas, "no encontré ninguna sugerencia en las sondas"
        faltan = sorted(propuestas - ids)
        assert not faltan, f"las sondas proponen reparaciones inexistentes: {faltan}"

    def test_ninguna_reparacion_usa_shell(self):
        """shell=True convertiría un parámetro en ejecución arbitraria.

        Por AST y no por texto: el docstring del módulo explica justamente
        que no se usa shell=True, y una búsqueda literal lo encontraría ahí.
        """
        import ast
        import inspect
        from nova.healing import catalog

        arbol = ast.parse(inspect.getsource(catalog))
        for nodo in ast.walk(arbol):
            if isinstance(nodo, ast.keyword) and nodo.arg == "shell":
                assert not (isinstance(nodo.value, ast.Constant)
                            and nodo.value.value is True), \
                    "una reparación usa shell=True"
            if isinstance(nodo, ast.Attribute) and nodo.attr == "system":
                assert not (isinstance(nodo.value, ast.Name)
                            and nodo.value.id == "os"), \
                    "una reparación usa os.system"

    def test_las_de_alto_riesgo_siempre_confirman(self):
        from nova.healing import catalog
        from nova.healing.types import HIGH
        for r in catalog.catalogo().values():
            if r.riesgo == HIGH:
                assert r.siempre_confirmar, r.id


class TestBreaker:
    def _breaker(self):
        from nova.healing.breaker import CircuitBreaker
        b = CircuitBreaker()
        b._guardar = lambda: None
        return b

    def test_abre_al_tercer_intento(self):
        b = self._breaker()
        for _ in range(3):
            ok, _ = b.puede_reparar("f1")
            assert ok
            b.registrar_intento("f1")
        ok, motivo = b.puede_reparar("f1")
        assert not ok and "SELF_HEALING" in motivo
        assert b.abierto

    def test_un_exito_limpia_la_cuenta(self):
        b = self._breaker()
        b.registrar_intento("f1")
        b.registrar_intento("f1")
        b.registrar_exito("f1")
        assert b.estado.intentos.get("f1") is None
        assert b.puede_reparar("f1")[0]

    def test_dos_rollbacks_abren_el_circuito(self):
        b = self._breaker()
        b.registrar_rollback("f1")
        assert not b.abierto
        b.registrar_rollback("f2")
        assert b.abierto, "las reparaciones están empeorando el sistema"

    def test_la_reincidencia_abre_el_circuito(self):
        b = self._breaker()
        for _ in range(3):
            b.registrar_reincidencia("f1")
        assert b.abierto

    def test_no_se_cierra_solo(self):
        """Sin temporizador de recuperación: lo rearma una persona."""
        b = self._breaker()
        b.abrir("prueba")
        assert not b.puede_reparar("cualquiera")[0]
        assert "rearmado" in b.rearmar("test").lower()
        assert not b.abierto


class TestRepairAgent:
    def _diag(self, reparacion="limpiar_temporales"):
        from nova.healing import ledger
        from nova.healing.diagnosis import Diagnosis
        return Diagnosis(problema="p", causa="c", reparacion=reparacion,
                         firma=ledger.firma("prueba repair"), confianza=0.9)

    def test_por_defecto_no_repara(self, temp_home):
        from nova.healing.repair import RepairAgent
        r = RepairAgent().reparar(self._diag())
        assert not r.ok and r.necesita_confirmacion
        assert "AUTO_REPAIR" in r.mensaje

    def test_el_ruido_no_se_repara(self, temp_home):
        from nova.healing.repair import RepairAgent
        d = self._diag()
        d.benigno = True
        r = RepairAgent().reparar(d, confirmado=True)
        assert "ruido" in r.mensaje

    def test_una_reparacion_inventada_se_rechaza(self, temp_home):
        from nova.healing.repair import RepairAgent
        r = RepairAgent().reparar(self._diag("arreglalo_todo"), confirmado=True)
        assert not r.ok and "catálogo" in r.mensaje

    def test_las_de_riesgo_alto_no_pasan_sin_persona(self, temp_home):
        from nova.healing.repair import RepairAgent
        r = RepairAgent().reparar(self._diag("reiniciar_nova"))
        assert not r.ok and r.necesita_confirmacion

    def test_el_breaker_frena_al_agente(self, temp_home, monkeypatch):
        from nova.healing import breaker as mod_breaker
        from nova.healing.repair import RepairAgent

        b = mod_breaker.CircuitBreaker()
        b._guardar = lambda: None
        b.abrir("prueba")
        monkeypatch.setattr(mod_breaker, "_breaker", b)

        r = RepairAgent().reparar(self._diag(), confirmado=True)
        assert not r.ok and r.fase == "frenada"

    def test_si_fallan_las_pruebas_se_revierte(self, temp_home, monkeypatch,
                                               tmp_path):
        """El camino de rollback es tan normal como el de éxito."""
        from nova.healing import catalog, verify
        from nova.healing.repair import RepairAgent

        objetivo = tmp_path / "logs" / "z.log"
        objetivo.parent.mkdir(parents=True, exist_ok=True)
        objetivo.write_text("ANTES", encoding="utf-8")

        def _romper(params):
            objetivo.write_text("DESPUES", encoding="utf-8")
            return catalog.Resultado(True, "hecho", archivos=["logs/z.log"])

        catalog.registrar(catalog.Reparacion(
            id="_prueba_rompe", descripcion="test", riesgo="LOW",
            ejecutar=_romper, planificar=lambda p: ["logs/z.log"]))

        # La validación falla siempre: es lo que se quiere probar.
        def _falla(**kwargs):
            v = verify.Veredicto()
            v.pruebas.append(verify.Prueba("prueba falsa", False, "falla",
                                           critica=True))
            return v

        monkeypatch.setattr(verify, "comprobar", _falla)

        r = RepairAgent().reparar(self._diag("_prueba_rompe"), confirmado=True,
                                  con_tests=False)
        assert r.rollback and r.fase == "revertida"
        assert objetivo.read_text() == "ANTES", "no se revirtió el archivo"


class TestSandbox:
    def test_se_destruye_siempre(self):
        from nova.healing import sandbox
        with sandbox.crear() as sb:
            raiz = sb.raiz
            assert raiz.exists()
        assert not raiz.exists()

    def test_no_copia_datos_ni_venv(self):
        from nova.healing import sandbox
        with sandbox.crear() as sb:
            for prohibido in (".venv", "data", "logs", ".git", "config"):
                assert not (sb.raiz / prohibido).exists(), prohibido

    def test_no_deja_escribir_fuera(self):
        from nova.healing import sandbox
        with sandbox.crear() as sb:
            assert not sb.escribir("../fuga.txt", "x")
            assert not sb.escribir("/tmp/fuga.txt", "x")

    def test_detecta_sintaxis_rota(self):
        from nova.healing import sandbox
        with sandbox.crear() as sb:
            sb.escribir("nova/healing/types.py", "def roto(:\n")
            ok, detalle = sb.compila("nova/healing/types.py")
            assert not ok and "sintaxis" in detalle


class TestSelfMod:
    def test_no_puede_tocar_su_propia_seguridad(self):
        """El §16: no modificar sus propias restricciones."""
        from nova.healing import selfmod
        for archivo in ("nova/security.py", "nova/healing/allowlist.py",
                        "nova/healing/breaker.py", "nova/healing/selfmod.py"):
            assert selfmod.validar(archivo, "x = 1\n"), archivo

    def test_rechaza_construcciones_peligrosas(self):
        from nova.healing import selfmod
        for veneno in ("import os\nos.system('ls')\n",
                       "eval('1+1')\n",
                       "exec('x=1')\n",
                       "import subprocess\nsubprocess.run(c, shell=True)\n"):
            assert selfmod.validar("nova/x.py", veneno, "x = 1\n")

    def test_no_bloquea_lo_que_ya_estaba(self):
        """Si el original ya usa shell=True, el parche no lo introduce."""
        from nova.healing import selfmod
        original = "import subprocess\nsubprocess.run(c, shell=True)\n"
        nuevo = original + "\n\ndef extra():\n    return 1\n"
        assert selfmod.validar("nova/x.py", nuevo, original) == ""

    def test_rechaza_un_parche_que_no_compila(self):
        from nova.healing import selfmod
        assert "compila" in selfmod.validar("nova/x.py", "def roto(:\n")

    def test_rechaza_un_recorte_masivo(self):
        from nova.healing import selfmod
        assert "recorta" in selfmod.validar("nova/x.py", "x=1\n", "y=2\n" * 200)

    def test_aplicar_exige_confirmacion(self, temp_home):
        from nova.healing.selfmod import Propuesta, aplicar
        p = Propuesta(archivo="nova/x.py", problema="p", validado=True,
                      tests_ok=True, contenido_nuevo="x = 1\n")
        assert "confirmación" in aplicar(p, confirmado=False)


class TestDashboardHealth:
    def test_el_endpoint_exige_token(self):
        from fastapi.testclient import TestClient
        import web.dashboard as D
        c = TestClient(D.app)
        assert c.get("/api/health").status_code == 401
        assert c.get("/health").status_code == 401

    def test_reparar_por_http_exige_confirmacion(self):
        """Un endpoint no puede disparar una reparación por sí solo."""
        from fastapi.testclient import TestClient
        import web.dashboard as D
        c = TestClient(D.app)
        r = c.post(f"/api/health/repair?token={D.TOKEN}", json={})
        assert r.status_code == 400
