"""Origem do insumo (`Substituição ou Novo`) na seleção do produto.

No catálogo a variante não é uma coluna: está no nome do produto
(OG/ORIGINAL, COM/COMPATÍVEL, REM). A requisição diz a variante pedida e a
migração precisa escolher o produto correspondente, sem confundir o mesmo
modelo pedido como ORIGINAL e como COMPATÍVEL (são itens distintos).
"""

import unittest
from collections import defaultdict
from datetime import datetime

from movimentos.migracao_requisicoes_2026 import (
    ClassificacaoItem,
    IndiceSimilaridade,
    Linha,
    Referencias,
    agrupar,
    classificar_item,
    familia_produto,
    normalizar,
    origem_insumo,
    variante_produto,
)

DATA = datetime(2026, 12, 3)


class OrigemInsumoTests(unittest.TestCase):
    """Coluna `Substituição ou Novo` -> origem canônica do insumo."""

    def test_variantes_reconhecidas(self):
        self.assertEqual(origem_insumo("ORIGINAL"), "ORIGINAL")
        self.assertEqual(origem_insumo("original"), "ORIGINAL")
        self.assertEqual(origem_insumo("COMPATÍVEL"), "COMPATIVEL")
        self.assertEqual(origem_insumo("COMPATIVEL"), "COMPATIVEL")
        self.assertEqual(origem_insumo("REVISADO"), "REVISADO")
        self.assertEqual(origem_insumo("Revisada"), "REVISADO")

    def test_valores_sem_variante_ficam_vazios(self):
        for valor in ("NOVO", "Reserva", "", "   ", "508", "AA061209"):
            with self.subTest(valor=valor):
                self.assertEqual(origem_insumo(valor), "")

    def test_textos_de_equipamento_nao_viram_origem(self):
        self.assertEqual(origem_insumo("11, 22, 33"), "")


class VarianteProdutoTests(unittest.TestCase):
    """Variante embutida no nome do produto."""

    def test_sufixos_de_variante(self):
        self.assertEqual(variante_produto("TONER KYOCERA TK 3182 OG"),
                         "ORIGINAL")
        self.assertEqual(variante_produto("TONER KYOCERA TK 3182 ORIGINAL"),
                         "ORIGINAL")
        self.assertEqual(variante_produto("TONER KYOCERA TK3182 COM"),
                         "COMPATIVEL")
        self.assertEqual(variante_produto("TONER KYOCERA TK 3182 REM"), "REM")

    def test_compativel_no_meio_do_nome(self):
        self.assertEqual(variante_produto("CILINDRO COMPATIVEL RICOH MPC2003"),
                         "COMPATIVEL")

    def test_com_sozinho_nao_e_variante(self):
        # "COM" é preposição em muitas descrições; só vale como variante no
        # fecho do nome ou antes de qualificador de chip.
        self.assertEqual(variante_produto("TECLADO COM FIO"), "")
        self.assertEqual(
            variante_produto("PLACA DE REDE PCI D-LINK WIFI COM ANTENA"), "")
        self.assertEqual(variante_produto("TONER HP CF258X/428 COM / CHIP"),
                         "COMPATIVEL")
        self.assertEqual(variante_produto("TONER BROTHER TN3492 COM (C1)"),
                         "COMPATIVEL")
        self.assertEqual(variante_produto("TONER HP ... COM SEM CHIP"),
                         "COMPATIVEL")

    def test_produto_neutro(self):
        self.assertEqual(variante_produto("TONER RICOH 3710"), "")


class FamiliaProdutoTests(unittest.TestCase):
    """Mesmo modelo em variantes diferentes tem a mesma família."""

    def test_variantes_do_mesmo_modelo(self):
        familia = familia_produto("TONER KYOCERA TK 3182 OG")
        self.assertEqual(familia, familia_produto("TONER KYOCERA TK3182 COM"))
        self.assertEqual(familia, familia_produto("TONER KYOCERA TK 3182 REM"))
        self.assertEqual(
            familia, familia_produto("TONER KYOCERA TK 3182 ORIGINAL"))

    def test_neutro_e_compartilha_familia_com_com(self):
        self.assertEqual(familia_produto("TONER RICOH 3710"),
                         familia_produto("TONER RICOH 3710 COM"))

    def test_familias_diferentes_nao_colidem(self):
        self.assertNotEqual(familia_produto("TONER RICOH 3710"),
                            familia_produto("TONER RICOH 377"))


PRODUTOS = [
    {"id": 3447, "name": "TONER KYOCERA TK 3182 OG", "type_id": 231,
     "is_asset": 0},
    {"id": 3189, "name": "TONER KYOCERA TK3182 COM", "type_id": 231,
     "is_asset": 0},
    {"id": 3924, "name": "TONER KYOCERA TK 3182 ORIGINAL", "type_id": 292,
     "is_asset": 0},
    {"id": 4008, "name": "TONER KYOCERA TK 3182 REM", "type_id": 231,
     "is_asset": 0},
    {"id": 3506, "name": "TONER RICOH 3710", "type_id": 231, "is_asset": 0},
    {"id": 2444, "name": "TONER RICOH 3710 COM", "type_id": 231, "is_asset": 0},
    {"id": 2900, "name": "TONER RICOH 3710 OG", "type_id": 231, "is_asset": 0},
    {"id": 3590, "name": "TONER TK3432", "type_id": 231, "is_asset": 0},
]


def _variantes(produtos):
    familias = defaultdict(lambda: defaultdict(list))
    for produto in produtos:
        if int(produto["is_asset"]):
            continue
        familia = familia_produto(produto["name"])
        if familia:
            familias[familia][variante_produto(produto["name"])].append(
                int(produto["id"]))
    return {familia: dict(variantes) for familia, variantes in familias.items()}


def _referencias(produtos=PRODUTOS, mapa=None):
    produtos = [dict(p) for p in produtos]
    return Referencias(
        clientes=None,
        produtos=IndiceSimilaridade(produtos),
        produtos_insumo=IndiceSimilaridade(
            [p for p in produtos if not int(p["is_asset"])]),
        tipos=IndiceSimilaridade([]),
        usuarios={},
        organizacoes=set(),
        transportes=set(),
        produtos_por_id={int(p["id"]): p["name"] for p in produtos},
        mapa_insumos=mapa or {},
        variantes_insumo=_variantes(produtos),
    )


class ClassificarComOrigemTests(unittest.TestCase):
    def test_compativel_escolhe_produto_com(self):
        refs = _referencias()
        achado = classificar_item("TONER RICOH SP3710SF", refs, {},
                                  "COMPATIVEL")
        self.assertEqual(achado.tipo, "INSUMO")
        self.assertEqual(achado.product_id, 2444)
        self.assertEqual(achado.origem, "COMPATIVEL")
        self.assertEqual(achado.aviso_origem, "")

    def test_original_escolhe_produto_og(self):
        refs = _referencias()
        achado = classificar_item("TONER RICOH SP3710SF", refs, {},
                                  "ORIGINAL")
        self.assertEqual(achado.product_id, 2900)

    def test_revisado_sem_rem_mantem_e_avisa(self):
        refs = _referencias()
        achado = classificar_item("TONER RICOH SP3710SF", refs, {},
                                  "REVISADO")
        self.assertEqual(achado.product_id, 3506)
        self.assertIn("REVISADO", achado.aviso_origem)

    def test_mapa_precede_e_a_origem_troca_a_variante(self):
        alias = "TONER  TK- 3182"
        refs = _referencias(mapa={normalizar(alias): 3447})

        original = classificar_item(alias, refs, {}, "ORIGINAL")
        self.assertEqual((original.product_id, original.metodo),
                         (3447, "mapa insumos"))

        compativel = classificar_item(alias, refs, {}, "COMPATIVEL")
        self.assertEqual(compativel.product_id, 3189)

        revisado = classificar_item(alias, refs, {}, "REVISADO")
        self.assertEqual(revisado.product_id, 4008)

    def test_origem_vazia_mantem_match_sem_trocar(self):
        refs = _referencias()
        achado = classificar_item("TONER RICOH SP3710SF", refs, {})
        self.assertEqual(achado.product_id, 3506)
        self.assertEqual(achado.origem, "")
        self.assertEqual(achado.aviso_origem, "")

    def test_sem_variante_no_catalogo_mantem_e_avisa(self):
        refs = _referencias()
        achado = classificar_item("TONER TK3432", refs, {}, "COMPATIVEL")
        self.assertEqual(achado.tipo, "INSUMO")
        self.assertEqual(achado.product_id, 3590)
        self.assertIn("sem produto da variante", achado.aviso_origem)

    def test_produto_de_variante_com_origem_vazia_avisa(self):
        refs = _referencias([
            {"id": 3447, "name": "TONER KYOCERA TK 3182 OG", "type_id": 231,
             "is_asset": 0},
        ], mapa={normalizar("TONER TK- 3182"): 3447})
        achado = classificar_item("TONER TK- 3182", refs, {})
        self.assertEqual(achado.product_id, 3447)
        self.assertIn("origem não informada", achado.aviso_origem)

    def test_cache_separa_origens(self):
        refs = _referencias(mapa={normalizar("TONER  TK- 3182"): 3447})
        cache = {}
        original = classificar_item("TONER  TK- 3182", refs, cache, "ORIGINAL")
        compativel = classificar_item("TONER  TK- 3182", refs, cache,
                                      "COMPATIVEL")
        self.assertNotEqual(original.product_id, compativel.product_id)
        self.assertEqual(len(cache), 2)


def _linha(alias, origem, produto_id, nome):
    classificacao = ClassificacaoItem(
        tipo="INSUMO", product_id=produto_id, type_id=None, referencia=nome,
        similaridade=1.0, metodo="mapa insumos", origem=origem)
    return Linha(
        planilha=2, cliente_id=1, cliente="CLIENTE", cliente_score=1.0,
        cliente_metodo="explicito", cliente_legado="CLIENTE", address_id=None,
        address_alias="", usuario_id=1, solicitante="ATILA", organizacao=1115,
        etiqueta="Alucom", envio=1, data=DATA, previsao=DATA, numero="461",
        req="SEPARADO", oficio="", observacao="", alias=alias,
        classificacao=classificacao, origem=origem, quantidade=1, entregue=0,
        categoria="AVULSO", antigos=(), antigos_ids=(), substituicao=origem,
        pat_numero=None, pat_id=None, separado_em=None, separador_id=None,
        separador="")


class AgrupamentoComOrigemTests(unittest.TestCase):
    def test_original_e_compativel_sao_itens_distintos(self):
        linhas = [
            _linha("TONER TK- 3182", "ORIGINAL", 3447, "TONER ... OG"),
            _linha("TONER TK- 3182", "COMPATIVEL", 3189, "TONER ... COM"),
            _linha("TONER TK- 3182", "COMPATIVEL", 3189, "TONER ... COM"),
        ]

        cabecalhos = agrupar(linhas)

        self.assertEqual(len(cabecalhos), 1)
        itens = cabecalhos[0].itens
        self.assertEqual(len(itens), 2)
        self.assertEqual({item.origem for item in itens},
                         {"ORIGINAL", "COMPATIVEL"})
        self.assertEqual(
            {item.classificacao.product_id for item in itens}, {3447, 3189})
        quantidades = {item.origem: item.quantidade for item in itens}
        self.assertEqual(quantidades["COMPATIVEL"], 2)


if __name__ == "__main__":
    unittest.main()
