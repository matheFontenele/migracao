"""Atualização diária do banco migrado a partir do dump legado."""

from .estado import (
    FONTES,
    carregar_estado,
    garantir_tabelas,
    gravar_estado,
    inicializar_estado,
    reconstruir_mapa_movimentos,
    carregar_mapa_movimentos,
)
from .diff import comparar, salvar_relatorios
from .aplicar import aplicar_status

__all__ = [
    "aplicar_status",
    "FONTES",
    "carregar_estado",
    "garantir_tabelas",
    "gravar_estado",
    "inicializar_estado",
    "reconstruir_mapa_movimentos",
    "carregar_mapa_movimentos",
    "comparar",
    "salvar_relatorios",
]