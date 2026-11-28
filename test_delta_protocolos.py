import unittest

from importar_delta_movimentos import renumerar_protocolo


def values(numero, details=None):
    return {"number": numero, "details": details}


class RenumerarProtocoloTests(unittest.TestCase):
    """`number` é o protocolo da entrega; não pode repetir dentro da base local."""

    def setUp(self):
        self.usados = {"562233", "562656"}
        self.proximo = [563532]

    def test_numero_livre_fica_como_esta(self):
        v = values("570000", "Aluguel")
        self.assertIsNone(renumerar_protocolo(v, self.usados, self.proximo))
        self.assertEqual(v["number"], "570000")
        self.assertEqual(v["details"], "Aluguel")
        self.assertIn("570000", self.usados)

    def test_colisao_recebe_proximo_livre(self):
        v = values("562233", "")
        self.assertEqual(renumerar_protocolo(v, self.usados, self.proximo), ("562233", "563532"))
        self.assertEqual(v["number"], "563532")
        self.assertEqual(v["details"], "Protocolo producao 562233")
        self.assertEqual(self.proximo[0], 563533)

    def test_proximo_pula_numeros_ja_usados(self):
        self.usados.add("563532")
        v = values("562656", "Aluguel Passado - Origem da Substituicao: 562656")
        original, novo = renumerar_protocolo(v, self.usados, self.proximo)
        self.assertEqual((original, novo), ("562656", "563533"))
        self.assertEqual(
            v["details"],
            "Aluguel Passado - Origem da Substituicao: 562656 | Protocolo producao 562656",
        )

    def test_numero_em_branco_nao_e_renumerado(self):
        v = values(None)
        self.assertIsNone(renumerar_protocolo(v, self.usados, self.proximo))
        self.assertIsNone(v["number"])

    def test_numero_numerico_e_comparado_como_texto(self):
        v = values(562233)
        self.assertIsNotNone(renumerar_protocolo(v, {"562233"}, [1]))

    def test_renumerados_nao_colidem_entre_si(self):
        usados, proximo = {"10"}, [11]
        vistos = set()
        for numero in ("10", "10", "11", "12"):
            v = values(numero)
            renumerar_protocolo(v, usados, proximo)
            vistos.add(v["number"])
        self.assertEqual(len(vistos), 4)


if __name__ == "__main__":
    unittest.main()
