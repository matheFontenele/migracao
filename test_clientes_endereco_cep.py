import unittest

from cadastros.clientes.migracao_cliente import (
    formatar_cep,
    parametro_sql,
    texto_legado,
)


class FormatarCepTests(unittest.TestCase):
    """CEP gravado em addresses.zip: vazio continua NULL, sem placeholder."""

    def test_vazio_fica_none(self):
        self.assertIsNone(formatar_cep(None))
        self.assertIsNone(formatar_cep(""))
        self.assertIsNone(formatar_cep("   "))
        self.assertIsNone(formatar_cep(float("nan")))

    def test_cep_valido_permanece(self):
        self.assertEqual(formatar_cep("60175205"), "60175205")
        self.assertEqual(formatar_cep(" 60175-205 "), "60175-20")

    def test_trunca_em_oito_caracteres(self):
        self.assertEqual(formatar_cep("60175205999"), "60175205")

    def test_nao_usa_placeholder_nulo(self):
        self.assertNotEqual(formatar_cep(None), "NULO")


class TextoSemPlaceholderTests(unittest.TestCase):
    """Texto do legado ausente vira None (NULL), nunca 'nan' float."""

    def test_ausente_ou_placeholder_viram_none(self):
        self.assertIsNone(texto_legado(None))
        self.assertIsNone(texto_legado(float("nan")))
        self.assertIsNone(texto_legado("nan"))
        self.assertIsNone(texto_legado("None"))
        self.assertIsNone(texto_legado("   "))

    def test_texto_real_permanece(self):
        self.assertEqual(texto_legado("  RUA X  "), "RUA X")
        self.assertEqual(texto_legado("0"), "0")


class ParametroSqlTests(unittest.TestCase):
    """Parâmetros NaN/NaT/NA chegam ao MySQL como NULL."""

    def test_na_convertido_para_none(self):
        self.assertIsNone(parametro_sql(float("nan")))
        self.assertIsNone(parametro_sql(None))

    def test_valores_validos_passam(self):
        self.assertEqual(parametro_sql("S/N"), "S/N")
        self.assertEqual(parametro_sql(0), 0)
        self.assertEqual(parametro_sql(""), "")


if __name__ == "__main__":
    unittest.main()
