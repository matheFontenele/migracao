"""Testes de ``atualizacao.clientes_diaria`` em SQLite (memória)."""
import unittest
from datetime import date, datetime

from sqlalchemy import create_engine, text

from atualizacao.clientes_diaria import aplicar
from atualizacao.diff import _mapa_clientes
from utils.mapeador import descobrir_id_organizacao

DIA = date(2026, 12, 14)

DDL = """
CREATE TABLE customers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    alias TEXT NOT NULL, name TEXT NOT NULL, cpf_cnpj TEXT NOT NULL,
    phone TEXT, email TEXT, organization_id INTEGER, parent_id INTEGER,
    created_at DATETIME, updated_at DATETIME, deleted_at DATETIME
);
CREATE TABLE addresses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    addressable_type TEXT NOT NULL, addressable_id INTEGER NOT NULL,
    alias TEXT NOT NULL, zip TEXT, street TEXT, number TEXT, details TEXT,
    district TEXT, city TEXT, state TEXT, country TEXT, contact_name TEXT,
    contact_phone TEXT, contact_email TEXT, legacy_customer_id INTEGER,
    reserved_customer_id INTEGER, created_at DATETIME, updated_at DATETIME,
    deleted_at DATETIME
);
CREATE TABLE aluguel_clientes (
    id INTEGER PRIMARY KEY, nome_razao_social TEXT, cpf_cnpj TEXT, cgc TEXT,
    cep TEXT, endereco TEXT, bairro TEXT, cidade TEXT, estado TEXT,
    telefone TEXT, celular TEXT, setor_id INTEGER, orgao_id INTEGER,
    created_at DATETIME, updated_at DATETIME, deleted_at DATETIME
);
CREATE TABLE aluguel_setor (
    id INTEGER PRIMARY KEY, nome TEXT, departamento_id INTEGER
);
CREATE TABLE aluguel_departamento (
    id INTEGER PRIMARY KEY, nome TEXT
);
CREATE TABLE legacy_sync_state (
    fonte TEXT PRIMARY KEY, ultimo_id INTEGER NOT NULL DEFAULT 0,
    ultimo_updated_at DATETIME, atualizado_em DATETIME NOT NULL
);
"""

class BaseClientesDiaria(unittest.TestCase):
    def setUp(self):
        self.novo = create_engine("sqlite://")
        self.legado = create_engine("sqlite://")
        for engine in (self.novo, self.legado):
            for comando in DDL.strip().split(";"):
                if comando.strip():
                    with engine.begin() as c:
                        c.execute(text(comando))

    def _estado(self, ultimo_id):
        with self.novo.begin() as c:
            c.execute(text(
                "INSERT INTO legacy_sync_state "
                "(fonte, ultimo_id, atualizado_em) VALUES "
                "('aluguel_clientes', :uid, :agora)"),
                {"uid": ultimo_id, "agora": datetime.now()})

    def _customer(self, cid, nome, org=None):
        with self.novo.begin() as c:
            c.execute(text(
                "INSERT INTO customers "
                "(id, alias, name, cpf_cnpj, organization_id) "
                "VALUES (:id, :n, :n, '00000000000000', :org)"),
                {"id": cid, "n": nome, "org": org})

    def _address(self, aid, addressable_id, legacy_id, deleted_at=None):
        with self.novo.begin() as c:
            c.execute(text(
                "INSERT INTO addresses "
                "(id, addressable_type, addressable_id, alias, "
                " legacy_customer_id, deleted_at) "
                "VALUES (:id, 'customer', :aid, 'x', :leg, :d)"),
                {"id": aid, "aid": addressable_id, "leg": legacy_id,
                 "d": deleted_at})

    def _setor(self, sid, nome, departamento_id):
        with self.novo.begin() as c:
            c.execute(text(
                "INSERT INTO aluguel_setor (id, nome, departamento_id) "
                "VALUES (:id, :n, :d)"),
                {"id": sid, "n": nome, "d": departamento_id})

    def _departamento(self, did, nome):
        with self.novo.begin() as c:
            c.execute(text(
                "INSERT INTO aluguel_departamento (id, nome) VALUES (:id, :n)"),
                {"id": did, "n": nome})

    def _cliente(self, cid, nome, setor_id=None, orgao_id=None,
                 updated_at=DIA, deleted_at=None, cpf_cnpj=None):
        with self.legado.begin() as c:
            c.execute(text(
                "INSERT INTO aluguel_clientes "
                "(id, nome_razao_social, cpf_cnpj, setor_id, orgao_id, "
                " created_at, updated_at, deleted_at) "
                "VALUES (:id, :n, :cpf, :s, :o, :t, :u, :d)"),
                {"id": cid, "n": nome, "cpf": cpf_cnpj, "s": setor_id,
                 "o": orgao_id, "t": datetime.combine(updated_at,
                                                      datetime.min.time()),
                 "u": datetime.combine(updated_at, datetime.min.time()),
                 "d": deleted_at})

    def _endereco_legacy(self, legacy_id):
        with self.novo.connect() as c:
            return c.execute(text(
                "SELECT id, addressable_id, deleted_at FROM addresses "
                "WHERE legacy_customer_id = :l"), {"l": legacy_id}
            ).mappings().first()

    def _total_addresses(self, legacy_id):
        with self.novo.connect() as c:
            return c.execute(text(
                "SELECT COUNT(*) FROM addresses WHERE legacy_customer_id = :l"
            ), {"l": legacy_id}).scalar()

    def _total_customers(self):
        with self.novo.connect() as c:
            return c.execute(text("SELECT COUNT(*) FROM customers")).scalar()

    # --- casos -------------------------------------------------------------

    def test_novo_mesmo_setor_reusa_irmao(self):
        self._estado(100)
        self._address(50, 777, 100)             # irmão já mapeado
        self._cliente(100, "IRMAO", setor_id=5, updated_at=date(2026, 11, 1))
        self._cliente(101, "NOVO DO MESMO SETOR", setor_id=5)

        resumo = aplicar(self.novo, self.legado, DIA)

        self.assertEqual(resumo["novos"], 1)
        self.assertEqual(resumo["criados_customer"], 0)
        novo = self._endereco_legacy(101)
        self.assertEqual(novo["addressable_id"], 777)

    def test_cenario_12221_casa_secretaria_2424(self):
        self._estado(12220)
        self._customer(2097, "PREFEITURA MUNICIPAL DE BARBALHA", 1122)
        self._customer(2424,
                       "SECRETARIA DE PLANEJAMENTO E GESTAO DO MUNICIPIO DE BARBALHA",
                       1122)
        self._customer(331,
                       "P M DE BARBALHA - SECRETARIA DE PLANEJAMENTO E GESTAO",
                       1115)
        self._setor(1734,
                    "SECRETARIA DE PLANEJAMENTO E GESTÃO DO MUNICIPIO DE BARBALHA",
                    447)
        self._departamento(447, "PREFEITURA MUNICIPAL DE BARBALHA")
        self._cliente(12221,
                      "PM DE BARBALHA - SECRETARIA DE PLANEJAMENTO E GESTÃO",
                      setor_id=1734, orgao_id=1311)

        resumo = aplicar(self.novo, self.legado, DIA)

        self.assertEqual(resumo["novos"], 1)
        self.assertEqual(resumo["criados_customer"], 0)
        self.assertEqual(self._total_customers(), 3)
        self.assertEqual(self._endereco_legacy(12221)["addressable_id"], 2424)

    def test_sem_match_cria_customer(self):
        self._estado(0)
        self._cliente(300, "ORGAO SEM PARECIDO NENHUM", setor_id=9,
                      orgao_id=9999)

        resumo = aplicar(self.novo, self.legado, DIA)

        self.assertEqual(resumo["criados_customer"], 1)
        endereco = self._endereco_legacy(300)
        with self.novo.connect() as c:
            org = c.execute(text(
                "SELECT organization_id FROM customers WHERE id = :id"),
                {"id": endereco["addressable_id"]}).scalar()
        self.assertEqual(org, descobrir_id_organizacao(9999))

    def test_idempotente_nao_duplica(self):
        self._estado(100)
        self._address(50, 777, 100)
        self._cliente(100, "IRMAO", setor_id=5, updated_at=date(2026, 11, 1))
        self._cliente(101, "NOVO DO MESMO SETOR", setor_id=5)

        aplicar(self.novo, self.legado, DIA)
        aplicar(self.novo, self.legado, DIA)

        self.assertEqual(self._total_addresses(101), 1)

    def test_excluido_marca_deleted_e_preserva_mapping(self):
        self._estado(100)
        self._address(50, 777, 100)
        self._cliente(100, "CLIENTE EXCLUIDO", setor_id=5,
                      updated_at=date(2026, 11, 1), deleted_at=DIA)

        resumo = aplicar(self.novo, self.legado, DIA)

        self.assertEqual(resumo["excluidos"], 1)
        endereco = self._endereco_legacy(100)
        self.assertEqual(endereco["id"], 50)
        self.assertIsNotNone(endereco["deleted_at"])
        with self.novo.connect() as c:
            self.assertEqual(_mapa_clientes(c), {100: 777})

if __name__ == "__main__":
    unittest.main()
