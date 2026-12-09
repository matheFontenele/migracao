import unittest

from cadastros.clientes.migracao_cliente import MigracaoClientes


def _entidades(*itens):
    """(id_legado, nome, organizacao[, cidade]) -> dict do formato do _carregar."""
    entidades = {}
    for item in itens:
        id_legado, nome, organizacao = item[:3]
        cidade = item[3] if len(item) > 3 else None
        entidades[id_legado] = {
            "nome": nome,
            "row": {"ORGANIZACAO": organizacao, "CIDADE": cidade, "CNPJ": "",
                    "created_at": None, "updated_at": None},
        }
    return entidades


def _org(_id, info):
    return info["row"]["ORGANIZACAO"]


class CanonicalizarEntidadesTests(unittest.TestCase):
    """Prefeituras/secretarias repetidas viram um único customer."""

    def setUp(self):
        self.obj = MigracaoClientes.__new__(MigracaoClientes)

    def test_nome_identico_mesma_org_e_pai(self):
        entidades = _entidades(
            (10, "GARANTIA", "ALUCOM"),
            (11, "GARANTIA", "ALUCOM"),
        )
        canon = self.obj._canonicalizar_entidades(entidades, _org)

        self.assertEqual(canon, {10: 10, 11: 10})

    def test_nome_equivalente_com_e_sem_acento(self):
        entidades = _entidades(
            (20, "SECRETARIA DE SAUDE DO MUNICÍPIO DE MARANGUAPE", "ALUCOM"),
            (21, "SECRETARIA DE SAUDE DO MUNICIPIO DE MARANGUAPE", "ALUCOM"),
        )
        canon = self.obj._canonicalizar_entidades(entidades, _org)

        self.assertEqual(canon[21], 20)

    def test_abreviacao_de_municipio_nao_separa(self):
        entidades = _entidades(
            (22, "SECRETARIA DE SAUDE DO M DE MONSENHOR TABOSA", "ALUCOM"),
            (23, "SECRETARIA DE SAUDE DO MUNICIPIO DE MONSENHOR TABOSA", "ALUCOM"),
        )
        canon = self.obj._canonicalizar_entidades(entidades, _org)

        self.assertEqual(canon[23], 22)

    def test_uf_redundante_do_municipio_nao_separa(self):
        entidades = _entidades(
            (24, "SECRETARIA DE SAUDE MUNICIPIO DE CAMOCIM", "ALUCOM", "CAMOCIM"),
            (25, "SECRETARIA DE SAUDE DO MUNICIPIO DE CAMOCIM-CE", "ALUCOM", "CAMOCIM"),
        )
        canon = self.obj._canonicalizar_entidades(entidades, _org)

        self.assertEqual(canon[25], 24)

    def test_uf_que_distingue_escritorios_nao_mescla(self):
        entidades = _entidades(
            (26, "IBRAM MUSEU IMPERIAL / RJ", "IP", "PETROPOLIS"),
            (27, "IBRAM MUSEU IMPERIAL / SP", "IP", "SAO PAULO"),
        )
        canon = self.obj._canonicalizar_entidades(entidades, _org)

        self.assertEqual(canon, {26: 26, 27: 27})

    def test_nomes_diferentes_nao_mesclam(self):
        entidades = _entidades(
            (30, "SECRETARIA DE SAUDE", "ALUCOM"),
            (31, "SECRETARIA DE EDUCACAO", "ALUCOM"),
        )
        canon = self.obj._canonicalizar_entidades(entidades, _org)

        self.assertEqual(canon, {30: 30, 31: 31})

    def test_organizacoes_diferentes_nao_mesclam(self):
        entidades = _entidades(
            (40, "PREFEITURA MUNICIPAL DE TAUA", "ALUCOM"),
            (41, "PREFEITURA MUNICIPAL DE TAUA", "IP"),
        )
        canon = self.obj._canonicalizar_entidades(entidades, _org)

        self.assertEqual(canon, {40: 40, 41: 41})

    def test_escopo_por_pai_separa_secretarias_homonimas(self):
        entidades = _entidades(
            (50, "SECRETARIA DE SAUDE", "ALUCOM"),
            (51, "SECRETARIA DE SAUDE", "ALUCOM"),
        )
        pais = {50: 900, 51: 901}
        canon = self.obj._canonicalizar_entidades(
            entidades, _org, chave_pai=lambda i, _info: pais[i]
        )

        self.assertEqual(canon, {50: 50, 51: 51})

    def test_principal_e_o_menor_id_do_grupo(self):
        entidades = _entidades(
            (61, "SECRETARIA DE SAUDE DO MUNICIPIO DE CAMOCIM", "ALUCOM"),
            (60, "SECRETARIA DE SAUDE DO MUNICIPIO DE CAMOCIM-CE", "ALUCOM"),
        )
        canon = self.obj._canonicalizar_entidades(entidades, _org)

        self.assertEqual(canon, {60: 60, 61: 60})

    def test_consolidar_info_traz_cnpj_das_copias(self):
        entidades = _entidades(
            (70, "SECRETARIA DE SAUDE", "ALUCOM"),
            (71, "SECRETARIA DE SAUDE", "ALUCOM"),
        )
        entidades[71]["row"]["CNPJ"] = "11.415.416/0001-97"
        canon = {70: 70, 71: 70}

        info = self.obj._consolidar_info(entidades, canon, 70)

        self.assertEqual(info["row"]["CNPJ"], "11.415.416/0001-97")
        self.assertEqual(entidades[70]["row"]["CNPJ"], "")


if __name__ == "__main__":
    unittest.main()
