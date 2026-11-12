"""Criterios de aceptación de la fase 1.3 de instrucciones."""

from __future__ import annotations

from pathlib import Path

import pytest

from nova.novacode import instructions, render
from nova.novacode.agent import Agente


@pytest.fixture
def home_aislado(tmp_path: Path, monkeypatch):
    home = tmp_path / "home"
    (home / ".config" / "novacode").mkdir(parents=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setenv("HOME", str(home))
    return home


def _capturar_system(monkeypatch):
    prompts: list[str] = []

    def pensar(system: str) -> str:
        prompts.append(system)
        return "Terminado."

    return prompts, pensar


def test_agents_de_300_lineas_llega_completo_al_system_prompt(
        tmp_path: Path, home_aislado, monkeypatch):
    contenido = "\n".join(f"regla de prueba {i:03d}" for i in range(300))
    (tmp_path / "AGENTS.md").write_text(contenido, encoding="utf-8")
    agente = Agente(tmp_path, modelo="prueba")
    prompts, pensar = _capturar_system(monkeypatch)
    monkeypatch.setattr(agente, "_pensar", pensar)

    agente.turno("haz la tarea")

    assert len(prompts) == 1
    assert "regla de prueba 000" in prompts[0]
    assert "regla de prueba 299" in prompts[0]


def test_las_instrucciones_se_recargan_entre_turnos(
        tmp_path: Path, home_aislado, monkeypatch):
    archivo = tmp_path / "AGENTS.md"
    archivo.write_text("versión inicial", encoding="utf-8")
    agente = Agente(tmp_path, modelo="prueba")
    prompts, pensar = _capturar_system(monkeypatch)
    monkeypatch.setattr(agente, "_pensar", pensar)

    agente.turno("primera pregunta")
    archivo.write_text("versión actualizada", encoding="utf-8")
    agente.turno("segunda pregunta")

    assert "versión inicial" in prompts[0]
    assert "versión actualizada" in prompts[1]
    assert "versión inicial" not in prompts[1]


def test_raiz_subdirectorio_y_ruta_extra_se_deduplican(
        tmp_path: Path, home_aislado):
    sub = tmp_path / "sub"
    sub.mkdir()
    raiz = tmp_path / "AGENTS.md"
    raiz.write_text("regla raíz", encoding="utf-8")
    (sub / "AGENTS.md").write_text("regla subdirectorio", encoding="utf-8")

    texto, avisos = instructions.cargar(tmp_path, extra=[str(raiz)])

    assert texto.count("regla raíz") == 1
    assert texto.count("regla subdirectorio") == 1
    assert avisos == []


def test_archivo_global_se_incluye_y_archivo_recortado_avisa(
        tmp_path: Path, home_aislado):
    global_ = home_aislado / ".config" / "novacode" / "AGENTS.md"
    global_.write_text("regla global", encoding="utf-8")
    local = tmp_path / "AGENTS.md"
    local.write_text("x" * 31, encoding="utf-8")

    texto, carga_avisos = instructions.cargar(tmp_path, tope=30)

    assert "regla global" in texto
    assert "x" * 30 in texto
    assert any("recortado a 30" in aviso for aviso in carga_avisos)


def test_el_recorte_se_anuncia_en_la_interfaz(
        tmp_path: Path, home_aislado, monkeypatch):
    (tmp_path / "AGENTS.md").write_text("z" * 20_001, encoding="utf-8")
    avisos: list[str] = []
    monkeypatch.setattr(render, "aviso", avisos.append)
    agente = Agente(tmp_path, modelo="prueba")

    agente._instrucciones()

    assert any("recortado a 20000" in aviso for aviso in avisos)
