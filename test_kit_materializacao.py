"""Fase B — materialização do kit na pivô/extra_id via registrar_movimento."""
import unittest

from movimentos.classificacao_flags import (
    EXC_KIT_SEM_PAI, KIT, KIT_SEM_PAI, classe_por_flags, resolver_kit,
)
from movimentos.migracao_movimentos import BaseMigracaoMovimento


def _objeto(dict_item_por_id=None):
    obj = object.__new__(BaseMigracaoMovimento)
    obj.now = '2026-01-01 00:00:00'
    obj.usuarios_validos = {1, 55}
    obj.mapa_ids_capa = {}
    obj.mapa_capas_compartilhado = {}
    obj.capas_reaproveitadas = 0
    obj.so_capa_id_counter = 1000
    obj.so_item_id_counter = 2000
    obj.mov_item_id_counter = 3000
    obj.extra_id_counter = 4000
    obj.shipment_id_counter = 5000
    obj.shipment_item_id_counter = 6000
    obj.servicos_mestre = []
    obj.service_itens_mestre = []
    obj.movimentos_mestre = []
    obj.movimento_itens_mestre = []
    obj.itens_extras_mestre = []
    obj._kits_emitidos = set()
    obj.pedidos_pai_inseridos = set()
    obj.equipamentos_alterados = []
    obj.shipments_mestre = []
    obj.shipment_items_mestre = []
    obj.shipment_movements_mestre = []
    obj.equipment_histories_mestre = []
    obj.dados = {
        'dict_item_por_id': dict_item_por_id if dict_item_por_id is not None
                            else {100: {"contract_id": 10}},
        'dict_refs_por_equipamento': {},
        'dict_ultimo_mov_equip': {},
        'dict_primeiro_item_por_contrato': {},
        'dict_tipo_por_equipamento': {},
        'saldos_por_id': {},
    }
    return obj


def _registrar(obj, **extra):
    base = dict(
        id_final=1, recipient_id=7, cliente_final_address_id=3, usuario_id=1,
        mov_date='2026-01-01', deleted_at_mov=None, contrato_id=10,
        organization_id=1115, contrato_item_id=100, equipment_id_ref=55,
        tipo_movimento_id=1, status_shipment=2, operation_type='ALUGUEL',
        status_equipment_id=2, history_reason='SHIPPING_CONFIRMED_RENT',
    )
    base.update(extra)
    return obj.registrar_movimento(**base)


class TestKitMaterializacao(unittest.TestCase):

    def test_kit_grava_pivo_e_extra_id(self):
        obj = _objeto()
        _capa, item_id, mov_item_id = _registrar(
            obj, is_kit_override=True, type_id_override=5)

        # service_order_items: item portador
        self.assertEqual(len(obj.service_itens_mestre), 1)
        item = obj.service_itens_mestre[0]
        self.assertEqual(item["contract_item_id"], 100)
        self.assertEqual(item["is_extra"], 1)
        self.assertEqual(item["is_exchange"], 0)
        self.assertEqual(item["quantity"], 1)
        self.assertEqual(item["status_id"], 3)
        self.assertIn("Equipamento Kit (item portador: 100)", item["details"])

        # pivô
        self.assertEqual(len(obj.itens_extras_mestre), 1)
        pivo = obj.itens_extras_mestre[0]
        self.assertEqual(pivo["service_order_item_id"], item_id)
        self.assertEqual(pivo["contract_item_id"], 100)
        self.assertEqual(pivo["type_id"], 5)
        self.assertEqual(pivo["quantity"], 1)
        self.assertEqual(pivo["fulfilled_quantity"], 0)
        self.assertEqual(pivo["removed_quantity"], 0)

        # movement_items.extra_id aponta para a pivô
        self.assertEqual(len(obj.movimento_itens_mestre), 1)
        self.assertEqual(obj.movimento_itens_mestre[0]["extra_id"], pivo["id"])
        self.assertEqual(obj.movimento_itens_mestre[0]["id"], mov_item_id)

    def test_kit_sem_override_nao_cria_pivo(self):
        obj = _objeto()
        _registrar(obj)
        self.assertEqual(obj.itens_extras_mestre, [])
        self.assertEqual(obj.service_itens_mestre[0]["is_extra"], 0)

    def test_reexecucao_nao_duplica_pivo(self):
        obj = _objeto()
        _registrar(obj, is_kit_override=True, type_id_override=5)
        # Mesmo movimento/equipamento é reaproveitado (devolve os ids existentes).
        _registrar(obj, is_kit_override=True, type_id_override=5)
        self.assertEqual(len(obj.itens_extras_mestre), 1)
        self.assertEqual(len(obj.service_itens_mestre), 1)

    def test_kit_sem_item_hospedeiro_valido_nao_cria_pivo(self):
        # contrato_item_id não pertence ao contrato informado -> vira None.
        obj = _objeto(dict_item_por_id={100: {"contract_id": 999}})
        _registrar(obj, is_kit_override=True, type_id_override=5)
        self.assertEqual(obj.itens_extras_mestre, [])
        self.assertIsNone(obj.service_itens_mestre[0]["contract_item_id"])
        self.assertEqual(obj.service_itens_mestre[0]["is_extra"], 0)


class TestCadeiaCompleta(unittest.TestCase):
    """Linha do Parquet (formato novo) → classificação → regras → pivô."""

    def test_linha_kit_com_host_gera_pivo(self):

        decisao = classe_por_flags(
            True, False, 10, None, kit_parent_item_id=100, novo_formato=True)
        self.assertEqual(decisao[0], KIT)

        host, tipo, exc = resolver_kit(
            decisao[0], 10, None, 100, 5,
            item_contrato_por_id={100: {"contract_id": 10}},
            tipo_e_kit=lambda t: t == 5)
        self.assertEqual((host, tipo, exc), (100, 5, None))

        obj = _objeto()
        contrato, item, avulso, is_kit, excedente, _, _ = obj.regras_item_contratos(
            10, host, 55, 7, {}, abater_saldo=True, classe_forcada=KIT)
        self.assertEqual((contrato, item, is_kit, excedente), (10, 100, True, False))
        self.assertEqual(obj.dados['saldos_por_id'], {})  # nada abatido

        _registrar(obj, is_kit_override=True, type_id_override=tipo)
        self.assertEqual(len(obj.itens_extras_mestre), 1)
        self.assertEqual(obj.itens_extras_mestre[0]["contract_item_id"], 100)
        self.assertEqual(obj.movimento_itens_mestre[0]["extra_id"],
                         obj.itens_extras_mestre[0]["id"])

    def test_linha_kit_sem_pai_vira_avulso(self):

        decisao = classe_por_flags(
            True, False, 10, None, kit_parent_item_id=None, novo_formato=True)
        self.assertEqual(decisao[0], KIT_SEM_PAI)
        host, tipo, exc = resolver_kit(
            decisao[0], 10, None, None, None,
            item_contrato_por_id={100: {"contract_id": 10}},
            tipo_e_kit=lambda t: t == 5)
        self.assertEqual((host, tipo, exc), (None, None, EXC_KIT_SEM_PAI))

        obj = _objeto()
        contrato, item, avulso, is_kit, excedente, _, _ = obj.regras_item_contratos(
            10, None, 55, 7, {}, abater_saldo=True, classe_forcada=KIT_SEM_PAI)
        self.assertIsNone(contrato)
        self.assertIsNone(item)
        self.assertTrue(avulso)
        self.assertFalse(is_kit or excedente)


if __name__ == '__main__':
    unittest.main()
