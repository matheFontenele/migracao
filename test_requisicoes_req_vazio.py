import unittest
from datetime import datetime
from types import SimpleNamespace

import pandas as pd

from movimentos.migracao_requisicoes_2026 import (
    REQS_SOMENTE_REQUISICAO,
    entregas_por_item,
    filtrar_req,
)


def _planilha(reqs: list[str]) -> pd.DataFrame:
    return pd.DataFrame({
        "Cliente": ["BASE SÃO LUÍS"] * len(reqs),
        "Etiquetas": ["Alucom"] * len(reqs),
        "Equipamento | Insumos": ["NOTEBOOK"] * len(reqs),
        "Req": reqs,
        "PAT": [""] * len(reqs),
        "Coluna 2": ["6"] * len(reqs),
    })


class FiltrarReqVazioTests(unittest.TestCase):
    """Linha sem `Req` entra só como requisição (decisão de 08/12/2026)."""

    def test_constante_cobre_somente_vazio(self):
        self.assertEqual(set(REQS_SOMENTE_REQUISICAO), {""})

    def test_mantem_linhas_de_req_vazio(self):
        df = _planilha(["", "Separado", "Parcial"])
        auditoria: list[dict] = []

        restante = filtrar_req(df, auditoria)

        self.assertEqual(len(restante), 3)
        self.assertEqual(auditoria, [])

    def test_ainda_exclui_enviado_e_cancelada(self):
        df = _planilha(["", "ENVIADO", "Cancelada", "ATENDIDA"])
        auditoria: list[dict] = []

        restante = filtrar_req(df, auditoria)

        self.assertEqual(list(restante["Req"]), [""])
        self.assertEqual(len(auditoria), 3)
        self.assertTrue(all(a["resultado"] == "IGNORADA" for a in auditoria))
        self.assertEqual({a["req"] for a in auditoria},
                         {"ENVIADO", "Cancelada", "ATENDIDA"})


def _linha(alias, pat_id, data, somente_requisicao):
    return SimpleNamespace(
        req="", alias=alias, classificacao=SimpleNamespace(tipo="EQUIPAMENTO"),
        pat_id=pat_id, separado_em=data, separador_id=1,
        motivo_movimento="", somente_requisicao=somente_requisicao,
        origem="", entregue=0)


class EntregasPorItemTests(unittest.TestCase):
    """Linha sem movimento não pode ser contabilizada como entregue."""

    def test_so_requisicao_nao_gera_entrega(self):
        data = datetime(2026, 12, 3)
        self.assertEqual(
            entregas_por_item([_linha("NOTEBOOK", 10, data, True)]), {})
        self.assertEqual(
            entregas_por_item([_linha("NOTEBOOK", 10, data, False)]),
            {("NOTEBOOK", ""): 1})


if __name__ == "__main__":
    unittest.main()
