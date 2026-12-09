import unittest

import pandas as pd

from movimentos.classificacao_flags import (
    AVULSO, EXC_ITEM_FORA_DO_CONTRATO, EXC_KIT_SEM_PAI, EXC_SEM_CONTRATO,
    EXC_TIPO_NAO_KIT, EXTRA_FALLBACK, KIT, KIT_SEM_PAI, REJEITAR,
    classe_por_flags, flag_booleana, resolver_kit, serie_booleana,
)


class TestClassePorFlags(unittest.TestCase):
    def test_flags_ausentes_com_item_seguem_heuristica(self):
        self.assertIsNone(classe_por_flags(None, None, 10, 100))
        self.assertIsNone(classe_por_flags(pd.NA, pd.NA, 10, 100))

    def test_flags_false_com_item_seguem_heuristica(self):
        self.assertIsNone(classe_por_flags(False, False, 10, 100))

    def test_kit_com_contrato(self):
        classe, motivo, origem = classe_por_flags(True, False, 10, None)
        self.assertEqual((classe, origem), (KIT, "FLAG_KIT"))
        self.assertIn("IS_EXTRA_KIT", motivo)

    def test_kit_ignora_item_do_parquet(self):
        classe, motivo, _ = classe_por_flags(True, None, 10, 100)
        self.assertEqual(classe, KIT)
        self.assertIn("ITEM IGNORADO", motivo)

    def test_kit_sem_contrato_rejeita(self):
        classe, motivo, _ = classe_por_flags(True, False, None, None)
        self.assertEqual(classe, REJEITAR)
        self.assertIn("KIT SEM CONTRATO", motivo)

    def test_kit_com_avulso_rejeita(self):
        classe, motivo, _ = classe_por_flags(True, True, 10, 100)
        self.assertEqual(classe, REJEITAR)
        self.assertIn("KIT+AVULSO", motivo)

    def test_avulso_flag_ignora_contrato_e_item(self):
        classe, motivo, origem = classe_por_flags(None, True, 10, 100)
        self.assertEqual((classe, origem), (AVULSO, "FLAG_AVULSO"))
        self.assertIn("IGNORADOS", motivo)

    def test_avulso_flag_sem_contrato(self):
        classe, _, origem = classe_por_flags(None, True, None, None)
        self.assertEqual((classe, origem), (AVULSO, "FLAG_AVULSO"))

    def test_sem_contrato_sem_flags_continua_avulso(self):
        classe, _, origem = classe_por_flags(None, None, None, None)
        self.assertEqual((classe, origem), (AVULSO, "SEM_CONTRATO"))

    def test_avulso_inferido_quando_flag_false(self):
        classe, motivo, origem = classe_por_flags(False, False, None, None)
        self.assertEqual((classe, origem), (AVULSO, "SEM_CONTRATO"))
        self.assertIn("INFERIDO", motivo)

    def test_extra_fallback_quando_usuario_marcou_nao_e_kit(self):
        classe, _, origem = classe_por_flags(False, False, 10, None)
        self.assertEqual((classe, origem), (EXTRA_FALLBACK, "FALLBACK"))

    def test_flag_booleana_tolera_texto_e_nulos(self):
        self.assertIs(flag_booleana("Sim"), True)
        self.assertIs(flag_booleana("NÃO"), False)
        self.assertIsNone(flag_booleana(""))
        self.assertIsNone(flag_booleana(float("nan")))
        self.assertIsNone(flag_booleana(pd.NA))
        self.assertIs(flag_booleana(1), True)
        self.assertIs(flag_booleana(0), False)

    def test_serie_booleana_tolera_texto_e_preserva_nulo(self):
        convertida = serie_booleana(pd.Series(["Sim", "Não", None], dtype=object))
        self.assertEqual(str(convertida.dtype), "boolean")
        self.assertEqual(convertida.iloc[:2].tolist(), [True, False])
        self.assertTrue(bool(convertida.isna().iloc[2]))


class TestClassePorFlagsFormatoNovo(unittest.TestCase):
    """Fase B: colunas novas de kit (``novo_formato=True``)."""

    def test_kit_com_host_preserva_item_e_vira_kit(self):
        classe, motivo, origem = classe_por_flags(
            True, False, 10, None, kit_parent_item_id=100, novo_formato=True)
        self.assertEqual((classe, origem), (KIT, "FLAG_KIT"))
        self.assertIn("HOSPEDEIRO", motivo)

    def test_kit_host_vem_do_contract_item_quando_parent_ausente(self):
        classe, _, _ = classe_por_flags(
            True, False, 10, 100, kit_parent_item_id=None, novo_formato=True)
        self.assertEqual(classe, KIT)

    def test_kit_sem_host_vira_kit_sem_pai(self):
        classe, motivo, origem = classe_por_flags(
            True, False, 10, None, kit_parent_item_id=None, novo_formato=True)
        self.assertEqual((classe, origem), (KIT_SEM_PAI, "FLAG_KIT_SEM_PAI"))
        self.assertIn("HOSPEDEIRO", motivo)

    def test_kit_sem_contrato_vira_kit_sem_pai(self):
        classe, motivo, _ = classe_por_flags(
            True, False, None, None, kit_parent_item_id=None, novo_formato=True)
        self.assertEqual(classe, KIT_SEM_PAI)
        self.assertIn("sem contrato", motivo)

    def test_kit_com_avulso_continua_rejeitando(self):
        classe, motivo, _ = classe_por_flags(
            True, True, 10, 100, kit_parent_item_id=100, novo_formato=True)
        self.assertEqual(classe, REJEITAR)
        self.assertIn("KIT+AVULSO", motivo)

    def test_legado_ainda_usa_heuristica(self):
        # Sem novo_formato, kit sem contrato continua rejeitando (compat.).
        classe, _, _ = classe_por_flags(True, False, None, None)
        self.assertEqual(classe, REJEITAR)


class TestResolverKit(unittest.TestCase):
    """Validação do hospedeiro e do tipo do kit do loader."""

    ITENS = {100: {"contract_id": 10}, 200: {"contract_id": 99}}

    def _chamar(self, **kw):
        padrao = dict(
            classe=KIT, contract_id=10, contract_item_id=None,
            kit_parent_item_id=100, kit_type_id=5,
            item_contrato_por_id=self.ITENS, tipo_e_kit=lambda t: t == 5,
        )
        padrao.update(kw)
        return resolver_kit(**padrao)

    def test_kit_valido_devolve_host_e_tipo(self):

        self.assertEqual(self._chamar(), (100, 5, None))

    def test_host_de_outro_contrato(self):

        _, _, codigo = self._chamar(kit_parent_item_id=200)
        self.assertEqual(codigo, EXC_ITEM_FORA_DO_CONTRATO)

    def test_host_inexistente(self):

        _, _, codigo = self._chamar(kit_parent_item_id=999)
        self.assertEqual(codigo, EXC_ITEM_FORA_DO_CONTRATO)

    def test_tipo_nao_kit(self):

        _, _, codigo = self._chamar(tipo_e_kit=lambda t: False)
        self.assertEqual(codigo, EXC_TIPO_NAO_KIT)

    def test_tipo_ausente(self):

        _, _, codigo = self._chamar(kit_type_id=None)
        self.assertEqual(codigo, EXC_TIPO_NAO_KIT)

    def test_kit_sem_pai_com_contrato(self):

        _, _, codigo = self._chamar(classe=KIT_SEM_PAI)
        self.assertEqual(codigo, EXC_KIT_SEM_PAI)

    def test_kit_sem_pai_sem_contrato(self):

        _, _, codigo = self._chamar(classe=KIT_SEM_PAI, contract_id=None)
        self.assertEqual(codigo, EXC_SEM_CONTRATO)

    def test_classe_normal_nao_gera_excecao(self):
        self.assertEqual(self._chamar(classe=None), (None, None, None))


if __name__ == "__main__":
    unittest.main()
