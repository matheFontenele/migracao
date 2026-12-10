import os
import re
import pandas as pd
import sqlalchemy as sa
from sqlalchemy import text
from datetime import datetime

from config.config import (
    CLIENTES_BLOQUEADOS,
    CLIENTES_ESTOQUE,
    ORGANIZACOES_BLOQUEADAS,
    MAPPING_ALUCOM,
    MAPPING_IP,
    MAPPING_MOREIA,
    MAPPING_AS,
)
from utils.sanetizador import executar_truncate_tabelas, limpar_valor_inteiro, limpar_valor_numerico, normalizar_para_match
from utils.depara_clientes import propagar_depara_duplicados

# ==============================================================================
# CONFIGURAÇÕES DE MAPEAMENTO E BLOQUEIO DE ORGANIZAÇÕES
# ==============================================================================
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# ==============================================================================
# FUNÇÕES AUXILIARES GENÉRICAS (usadas por todos os tipos de movimento)
# ==============================================================================
def limpar_codigo(val):
    if pd.isna(val):
        return ""
    s = str(val).strip()
    return s[:-2] if s.endswith(".0") else s


def _valor_candidato(candidato, campo):
    if isinstance(candidato, dict):
        return candidato.get(campo)
    if hasattr(candidato, "get"):
        try:
            return candidato.get(campo)
        except Exception:
            pass
    return None


def _como_int(valor):
    try:
        if pd.isna(valor):
            return None
    except (TypeError, ValueError):
        pass
    try:
        return int(valor)
    except (TypeError, ValueError):
        return None


def sanitizar_address_ids_invalidos(registros, addresses_validos, campo="address_id"):
    """Zera vínculos de endereço que não existem em `addresses`.

    Um único valor inválido aborta o lote inteiro na FK
    `service_order_items_address_id_foreign`. Em vez de falhar sem indicar a
    linha culpada, o vínculo é removido e os valores são reportados.
    """
    invalidos = set()
    for registro in registros:
        valor = registro.get(campo)
        if valor is None:
            continue
        try:
            if pd.isna(valor):
                continue
        except (TypeError, ValueError):
            pass
        endereco_id = limpar_valor_inteiro(valor)
        if endereco_id not in addresses_validos:
            invalidos.add(endereco_id)
            registro[campo] = None
    return invalidos


CAMPOS_CLIENTE_LEGADO = ("cliente_id", "legacy_customer_id", "cliente_legado_id")
CAMPOS_CLIENTE_REFATORADO = ("last_movement_item_customer_id", "customer_id", "recipient_customer_id")


def selecionar_equipamento_por_tombo(candidatos, clientes_estoque=None, clientes_estoque_ref=None):
    """Escolhe uma copia deterministica do tombo.

    Preferencia: nao insumo (toner/cartucho) e nao vinculado a base/estoque.
    Se todas as copias forem base, mantem a escolha deterministica por menor ID.
    """
    candidatos = list(candidatos)
    if not candidatos:
        return None
    clientes_estoque = CLIENTES_ESTOQUE if clientes_estoque is None else set(clientes_estoque)
    clientes_estoque_ref = set(clientes_estoque_ref or ())

    def nome(candidato):
        for campo in ("name", "nome_equipamento", "nome", "equipamento"):
            valor = _valor_candidato(candidato, campo)
            if valor:
                return valor
        return ""

    def eh_insumo(candidato):
        return bool(re.search(r'(?<!\w)(?:TONER|CARTUCHO)(?!\w)', str(nome(candidato) or ''), re.IGNORECASE))

    def eh_base(candidato):
        if _valor_candidato(candidato, "cliente_estoque") or _valor_candidato(candidato, "is_base"):
            return True
        for campo in CAMPOS_CLIENTE_LEGADO:
            cliente = _como_int(_valor_candidato(candidato, campo))
            if cliente is not None and cliente in clientes_estoque:
                return True
        for campo in CAMPOS_CLIENTE_REFATORADO:
            cliente = _como_int(_valor_candidato(candidato, campo))
            if cliente is not None and cliente in clientes_estoque_ref:
                return True
        return False

    nao_insumos = [c for c in candidatos if not eh_insumo(c)]
    preferidos = nao_insumos or candidatos
    fora_da_base = [c for c in preferidos if not eh_base(c)]
    escolhidos = fora_da_base or preferidos
    return min(escolhidos, key=lambda c: int(_valor_candidato(c, "id")))


def selecionar_situacao_preferida_por_tombo(candidatos):
    selecionado = selecionar_equipamento_por_tombo(candidatos)
    return None if selecionado is None else selecionado['situacao']

def descobrir_id_organizacao_destino(id_legado):
    """Mapeia o ID do legado para o ID correspondente no banco novo."""
    if pd.isna(id_legado):
        return 1115
    id_legado_int = int(id_legado)
    if id_legado_int in MAPPING_ALUCOM:
        return 1115
    elif id_legado_int in MAPPING_IP:
        return 1311
    elif id_legado_int in MAPPING_MOREIA:
        return 1122
    elif id_legado_int in MAPPING_AS:
        return 1378
    return id_legado_int

def montar_item_volume(volume_id, item_movimento, movement_item_id, agora):
    """Item de volume com o equipamento/insumo do item de movimento.

    A UI lê ``volume_items.equipment_id``/``product_item_id`` (não o item de
    movimento) e a conferência por scanner filtra por essas colunas; sem elas
    o volume mostra "undefined - undefined". Os campos vêm do PRÓPRIO item de
    movimento escolhido, nunca de uma nova busca por equipamento — o mesmo
    equipamento pode aparecer mais de uma vez no movimento.
    """
    equipment_id = item_movimento.get("equipment_id")
    product_item_id = item_movimento.get("product_item_id")
    return {
        "volume_id": volume_id,
        "equipment_id": (
            None if equipment_id is None or pd.isna(equipment_id) else int(equipment_id)
        ),
        "product_item_id": (
            None
            if product_item_id is None or pd.isna(product_item_id)
            else int(product_item_id)
        ),
        "movement_item_id": movement_item_id,
        "quantity": 1,
        "created_at": agora,
        "updated_at": agora,
    }


def resetar_saldo_contract_items(engine):
    print("🔄 Resetando available_quantity de contract_items para o valor original (quantity)...")
    with engine.begin() as conn:
        conn.execute(text("UPDATE contract_items SET available_quantity = quantity"))
    print("   ✅ Saldos reestabelecidos.")


def liberar_equipamentos_clientes_estoque(engine_new, engine_legado):
    """Libera para locação os equipamentos alugados para clientes internos de
    estoque/base (CLIENTES_ESTOQUE), que não existem no banco refatorado.

    Regra:
      - considera o ÚLTIMO movimento válido do equipamento no legado;
      - só atua quando o destinatário é um cliente de CLIENTES_ESTOQUE e o
        equipamento está ALUGADO (situação 1);
      - status destino = 1 (DISPONÍVEL PARA LOCAÇÃO);
      - endereço = endereço BASE da organização (fallback: primeiro endereço);
      - registra equipment_history com o motivo WAREHOUSE_CLIENT_RELEASE.
    """
    if not CLIENTES_ESTOQUE:
        print("   ℹ️ CLIENTES_ESTOQUE vazio: nenhuma liberação de estoque será feita.")
        return 0

    ids_clientes = ",".join(str(int(i)) for i in sorted(CLIENTES_ESTOQUE))
    query_legado = text(f"""
        SELECT DISTINCT eq.id AS equipment_id
        FROM aluguel_equipamentos eq
        WHERE eq.deleted_at IS NULL
          AND eq.situacao_id = 1
          AND (
              -- Último movimento real: data e id, nunca MAX(item_id).
              -- Os IDs de aluguel_movimento_itens não são cronológicos
              -- (lotes recriam itens com IDs maiores para movimentos antigos),
              -- então MAX(mi.id) elegia um aluguel antigo para a base/estoque.
              SELECT m2.cliente_id
              FROM aluguel_movimento_itens mi2
              INNER JOIN aluguel_movimento m2 ON m2.id = mi2.movimento_id
              WHERE mi2.equipamento_id = eq.id
                AND mi2.deleted_at IS NULL
                AND m2.deleted_at IS NULL
              ORDER BY m2.data DESC, m2.id DESC
              LIMIT 1
          ) IN ({ids_clientes})
    """)

    with engine_legado.connect() as conn_legado:
        equipamentos = sorted(
            {int(row[0]) for row in conn_legado.execute(query_legado)}
        )

    if not equipamentos:
        print("   ℹ️ Nenhum equipamento alugado para clientes de estoque no legado.")
        return 0

    ids_equipamentos = ",".join(str(i) for i in equipamentos)
    atualizado_em = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

    with engine_new.begin() as conn:
        rows = conn.execute(text(f"""
            SELECT id, current_organization_id
            FROM equipments
            WHERE id IN ({ids_equipamentos})
        """)).fetchall()

        if not rows:
            print("   ℹ️ Equipamentos de estoque ainda não existem no banco novo.")
            return 0

        mapa_endereco_base = {}
        for org_id in {int(row[1]) for row in rows if row[1] is not None}:
            endereco = conn.execute(text("""
                SELECT id
                FROM addresses
                WHERE addressable_id = :org_id
                  AND deleted_at IS NULL
                ORDER BY (UPPER(alias) LIKE '%BASE%') DESC, id ASC
                LIMIT 1
            """), {"org_id": org_id}).fetchone()
            if endereco:
                mapa_endereco_base[org_id] = int(endereco[0])

        updates = [{
            "e_id": int(row[0]),
            "addr_id": mapa_endereco_base.get(int(row[1])) if row[1] is not None else None,
        } for row in rows]

        conn.execute(text("""
            UPDATE equipments
            SET status_id = 1,
                address_id = COALESCE(:addr_id, address_id),
                last_movement_item_customer_id = NULL,
                deleted_at = NULL
            WHERE id = :e_id
        """), updates)

        historico = [{
            "equipment_id": item["e_id"],
            "occurred_at": atualizado_em,
        } for item in updates]

        conn.execute(text("""
            INSERT INTO equipment_history
                (equipment_id, status_id, occurred_at, is_conversion, reason, user_id)
            SELECT :equipment_id, 1, :occurred_at, 0, 'WAREHOUSE_CLIENT_RELEASE', 1
            FROM DUAL
            WHERE NOT EXISTS (
                SELECT 1
                FROM equipment_history
                WHERE equipment_id = :equipment_id
                  AND reason = 'WAREHOUSE_CLIENT_RELEASE'
            )
        """), historico)

    print(
        f"   ✅ {len(updates)} equipamento(s) de clientes de estoque "
        f"liberados para locação (status 1)."
    )
    return len(updates)

# ==============================================================================
# CARGA DE DADOS COMPARTILHADOS
# ==============================================================================
def carregar_dados_compartilhados(engine_legado, engine_new):
    print("📖 Carregando dados compartilhados do legado e do banco novo...")

    with engine_legado.connect() as conn:
        df_equipamentos_legado = pd.read_sql(
            "SELECT id, numero, situacao_id, updated_at FROM aluguel_equipamentos", conn
        )
        df_clientes_legado = pd.read_sql("SELECT id FROM aluguel_clientes", conn)
        df_movimentos_legado = pd.read_sql("""
            SELECT id, data, tipo_id, cliente_id, usuario_id, updated_at, deleted_at 
            FROM aluguel_movimento 
            WHERE deleted_at IS NULL
        """, conn)
        df_movimentos_legado['cliente_id'] = df_movimentos_legado['cliente_id'].fillna(0).astype(int)
        df_movimentos_legado['usuario_id'] = df_movimentos_legado['usuario_id'].fillna(0).astype(int)
        df_movimento_item_legado = pd.read_sql(
            "SELECT id, movimento_id, equipamento_id FROM aluguel_movimento_itens", conn
        )

    with engine_new.connect() as conn:

        df_vinculos = pd.read_sql("SELECT customer_id, contract_id FROM contract_recipient_customers", conn)

        query_contratos_itens = text("""
            SELECT
                crc.customer_id AS cliente_id,
                co.name AS contract_name,
                co.customer_id,
                ad.legacy_customer_id AS legacy_client_id,
                ad.alias AS customer_name,
                co.id AS contract_id,
                ci.id AS contract_item_id,
                ci.alias AS alias_item_contract,
                ci.description,
                ci.quantity,
                ci.available_quantity
            FROM contract_items ci
            INNER JOIN event_additives ev ON ev.id = ci.event_additive_id
            INNER JOIN contract_events ce ON ce.id = ev.event_id
            INNER JOIN contracts co ON co.id = ce.contract_id
            INNER JOIN contract_recipient_customers crc ON crc.contract_id = co.id
            INNER JOIN addresses ad ON ad.addressable_id = crc.customer_id AND ad.addressable_type = 'customer'
            ORDER BY ci.created_at DESC;
        """)
        df_contratos_itens = pd.read_sql(query_contratos_itens, conn)
        
        query_saldos = text("""
            SELECT
                coi.id AS contract_item_id,
                coi.alias AS contract_item_alias,
                coi.description AS contract_item_description,
                con.id AS contract_id,
                con.name AS contract_name,
                coi.quantity,
                coi.available_quantity
            FROM contract_items coi
            INNER JOIN event_additives ev ON coi.event_additive_id = ev.id
            INNER JOIN contract_events cov ON ev.event_id = cov.id
            INNER JOIN contracts con ON cov.contract_id = con.id
        """)
        df_saldos_contract_items = pd.read_sql(query_saldos, conn)

        df_equipamentos_refatorado = pd.read_sql(
            "SELECT id, number, name, current_organization_id, last_movement_item_customer_id, deleted_at FROM equipments", conn
        )
        
        df_enderecos_valido = pd.read_sql(
            "SELECT id, addressable_id, legacy_customer_id FROM addresses WHERE legacy_customer_id IS NOT NULL", conn
        )

        clientes_estoque_ref = {
            int(row['addressable_id'])
            for _, row in df_enderecos_valido.iterrows()
            if _como_int(row['legacy_customer_id']) in CLIENTES_ESTOQUE
        }

        query_primeiro_item = text("""
            SELECT c.customer_id, c.id AS contract_id, ci.id AS contract_item_id
            FROM contract_items ci
            JOIN event_additives ea ON ea.id = ci.event_additive_id
            JOIN contract_events ce ON ce.id = ea.event_id
            JOIN contracts c ON c.id = ce.contract_id
            ORDER BY ci.id ASC
        """)
        df_primeiro_item = pd.read_sql(query_primeiro_item, conn)
        df_primeiro_item = df_primeiro_item.drop_duplicates(subset=['customer_id'], keep='first')

        query_primeiro_item_por_contrato = text("""
            SELECT c.id AS contract_id, ci.id AS contract_item_id
            FROM contract_items ci
            JOIN event_additives ea ON ea.id = ci.event_additive_id
            JOIN contract_events ce ON ce.id = ea.event_id
            JOIN contracts c ON c.id = ce.contract_id
            ORDER BY c.id ASC, ci.id ASC
        """)
        df_primeiro_item_por_contrato = pd.read_sql(query_primeiro_item_por_contrato, conn)
        df_primeiro_item_por_contrato = df_primeiro_item_por_contrato.drop_duplicates(subset=['contract_id'], keep='first')

        query_refs_equipamentos = text("""
            SELECT
                eqp.id AS equipment_id,
                prod.id AS product_id,
                types.id AS type_id
            FROM equipments eqp
            INNER JOIN product_items proditem ON eqp.product_item_id = proditem.id
            INNER JOIN products prod ON proditem.product_id = prod.id
            INNER JOIN types ON prod.type_id = types.id
        """)
        result_refs = conn.execute(query_refs_equipamentos).fetchall()
        dict_refs_por_equipamento = {
            int(row.equipment_id): {
                'type_id': int(row.type_id), 
                'product_id': int(row.product_id)
            }
            for row in result_refs
        }

    # ----------------------------------------------------------------------
    # Construção dos dicionários de lookup O(1)
    # ----------------------------------------------------------------------
    dict_tombo_por_equip_id = {
        row['id']: limpar_codigo(row['numero'])
        for _, row in df_equipamentos_legado.iterrows()
        if pd.notna(row['numero'])
    }
    df_equipamentos_ativos = df_equipamentos_refatorado[
        df_equipamentos_refatorado['deleted_at'].isna()
    ].sort_values('id')
    
    candidatos_por_number = {}
    for _, row in df_equipamentos_ativos.iterrows():
        chave = limpar_codigo(row['number'])
        if chave:
            candidatos_por_number.setdefault(chave, []).append(row)
    dict_equip_ref_por_number = {
        chave: int(selecionar_equipamento_por_tombo(
            candidatos, clientes_estoque_ref=clientes_estoque_ref)['id'])
        for chave, candidatos in candidatos_por_number.items()
    }
    
    ids_equipamentos_ref = set(df_equipamentos_refatorado['id'].astype(int))
    dict_movimentos_legado = {row['id']: row for _, row in df_movimentos_legado.iterrows()}
    
    dict_cliente_adress = dict(zip(
        df_enderecos_valido['legacy_customer_id'].astype(int),
        df_enderecos_valido['addressable_id'].astype(int)
    ))
    dict_endereco_por_legacy_client = dict(zip(
        df_enderecos_valido['legacy_customer_id'].astype(int),
        df_enderecos_valido['id'].astype(int)
    ))

    # Cópias mescladas na migração de clientes não têm address próprio:
    # herdam o endereço do cliente principal.
    propagar_depara_duplicados(dict_cliente_adress)
    propagar_depara_duplicados(dict_endereco_por_legacy_client)
    
    dict_primeiro_item_por_cliente = dict(zip(
        df_primeiro_item['customer_id'].astype(int),
        df_primeiro_item['contract_item_id'].astype(int)
    ))
    dict_primeiro_contrato_por_cliente = dict(zip(
        df_primeiro_item['customer_id'].astype(int),
        df_primeiro_item['contract_id'].astype(int)
    ))
    dict_primeiro_item_por_contrato = dict(zip(
        df_primeiro_item_por_contrato['contract_id'].astype(int),
        df_primeiro_item_por_contrato['contract_item_id'].astype(int)
    ))

    dict_contratos_vinculados = df_vinculos.groupby('customer_id')['contract_id'].apply(list).to_dict()

    dict_contrato_item_por_chave = {
        (
            int(row['cliente_id']),
            int(row['contract_id']),
            normalizar_para_match(row['alias_item_contract']),
            normalizar_para_match(row['description'])
        ): {
            'id': int(row['contract_item_id']),
            'contract_id': int(row['contract_id']),
            'available_quantity': limpar_valor_numerico(row['available_quantity']),
            'original_quantity': limpar_valor_numerico(row['available_quantity'])
        }
        for _, row in df_contratos_itens.iterrows()
        if pd.notna(row['alias_item_contract']) and pd.notna(row['cliente_id'])
    }

    dict_contrato_item_aluguel_por_chave = {}
    dict_contrato_aluguel_por_chave = {}

    for _, row in df_contratos_itens.iterrows():
        if pd.isna(row['legacy_client_id']) or pd.isna(row['alias_item_contract']):
            continue

        legacy_client_id = limpar_valor_inteiro(row['legacy_client_id'])
        contract_id = limpar_valor_inteiro(row['contract_id'])
        contract_item_id = limpar_valor_inteiro(row['contract_item_id'])
        if not legacy_client_id or not contract_id or not contract_item_id:
            continue

        info_item = {
            'id': contract_item_id,
            'contract_id': contract_id,
            'available_quantity': limpar_valor_numerico(row['available_quantity']),
            'original_quantity': limpar_valor_numerico(row['available_quantity'])
        }

        chave_contrato = (legacy_client_id, contract_id)
        dict_contrato_aluguel_por_chave.setdefault(chave_contrato, {
            'contract_id': contract_id,
            'first_contract_item_id': dict_primeiro_item_por_contrato.get(contract_id, contract_item_id)
            })

        chave_item = (
            legacy_client_id,
            contract_id,
            normalizar_para_match(row['alias_item_contract']),
            normalizar_para_match(row['description'])
        )
        dict_contrato_item_aluguel_por_chave.setdefault(chave_item, info_item)

    saldos_por_id = {
        int(row['contract_item_id']): limpar_valor_numerico(row['available_quantity'])
        for _, row in df_saldos_contract_items.iterrows()
        if pd.notna(row['contract_item_id'])
    }
    dict_contrato_por_item = {
        int(row['contract_item_id']): int(row['contract_id'])
        for _, row in df_saldos_contract_items.iterrows()
        if pd.notna(row['contract_item_id']) and pd.notna(row['contract_id'])
    }
    dict_item_por_id = {
        int(row['contract_item_id']): {
            'contract_id': int(row['contract_id']),
            'alias': row['contract_item_alias'],
            'description': row['contract_item_description'],
        }
        for _, row in df_saldos_contract_items.iterrows()
        if pd.notna(row['contract_item_id']) and pd.notna(row['contract_id'])
    }

    # Mantém o dicionário legacy apenas para a lógica de 'is_kit_override' do Aluguel
    dict_tipo_por_equipamento = {
        k: v['type_id'] for k, v in dict_refs_por_equipamento.items()
    }

    print(f"   ✅ {len(dict_contrato_item_por_chave)} combinações (cliente, contrato, item, descrição) indexadas.")
    print(f"   ✅ {len(dict_refs_por_equipamento)} mapeamentos de type/product indexados para os equipamentos.")

    return {
        "dict_tombo_por_equip_id": dict_tombo_por_equip_id,
        "dict_equip_ref_por_number": dict_equip_ref_por_number,
        "ids_equipamentos_ref": ids_equipamentos_ref,
        "dict_movimentos_legado": dict_movimentos_legado,
        "dict_cliente_adress": dict_cliente_adress,
        "dict_endereco_por_legacy_client": dict_endereco_por_legacy_client,
        "clientes_estoque_ref": clientes_estoque_ref,
        "dict_primeiro_item_por_cliente": dict_primeiro_item_por_cliente,
        "dict_primeiro_contrato_por_cliente": dict_primeiro_contrato_por_cliente,
        "dict_primeiro_item_por_contrato": dict_primeiro_item_por_contrato,
        "dict_contratos_vinculados": dict_contratos_vinculados,
        "dict_contrato_item_por_chave": dict_contrato_item_por_chave,
        "dict_contrato_item_aluguel_por_chave": dict_contrato_item_aluguel_por_chave,
        "dict_contrato_aluguel_por_chave": dict_contrato_aluguel_por_chave,
        "dict_tipo_por_equipamento": dict_tipo_por_equipamento,
        "dict_refs_por_equipamento": dict_refs_por_equipamento,
        "saldos_por_id": saldos_por_id,
        "dict_contrato_por_item": dict_contrato_por_item,
        "dict_item_por_id": dict_item_por_id,
        "df_movimento_item_legado": df_movimento_item_legado,
    }

# ==============================================================================
# CLASSE PAI: A ABSTRAÇÃO ABSOLUTA DE MOVIMENTOS
# ==============================================================================

class BaseMigracaoMovimento:
    def __init__(self, engine_new, engine_legado, dados_compartilhados, start_counter=1, limpar_ambiente = False):
        self.engine_new = engine_new
        self.engine_legado = engine_legado
        self.dados = dados_compartilhados
        self.now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        self.limpar_ambiente = limpar_ambiente
        # Atualização diária: quando definido, o módulo processa apenas os
        # movimentos legados informados (ids de ``aluguel_movimento``) em vez
        # de todo o histórico. O orquestrador da diária seta este atributo
        # após construir a instância, sem alterar as assinaturas dos filhos.
        self.somente_ids = None

        with self.engine_new.connect() as conn:
            max_so = conn.execute(text("SELECT COALESCE(MAX(id), 0) FROM service_orders")).scalar()
            max_mov = conn.execute(text("SELECT COALESCE(MAX(id), 0) FROM movements")).scalar()
            max_so_item = conn.execute(text("SELECT COALESCE(MAX(id), 0) FROM service_order_items")).scalar()
            max_mov_item = conn.execute(text("SELECT COALESCE(MAX(id), 0) FROM movement_items")).scalar()
            max_extra = conn.execute(text("SELECT COALESCE(MAX(id), 0) FROM service_order_item_extra_equipments")).scalar()

            max_ship = conn.execute(text("SELECT COALESCE(MAX(id), 0) FROM shipments")).scalar()
            max_ship_item = conn.execute(text("SELECT COALESCE(MAX(id), 0) FROM shipment_items")).scalar()

            # Busca usuários válidos para fallback global (evita quebra de Foreign Key)
            res_users = conn.execute(text("SELECT id FROM users")).fetchall()
            self.usuarios_validos = set(row[0] for row in res_users)
        
        # Contadores blindados
        self.so_capa_id_counter = max(max_so, max_mov) + 1
        self.so_item_id_counter = max_so_item + 1
        self.mov_item_id_counter = max_mov_item + 1
        self.extra_id_counter = max_extra + 1

        # Contadores de Carregamento de Transporte (Shipment)
        self.shipment_id_counter = max_ship + 1
        self.shipment_item_id_counter = max_ship_item + 1
        
        # Dicionário para gerenciar os IDs gerados em memória
        self.mapa_ids_capa = {}
        # Capas já criadas NESTA execução por qualquer módulo, por número do
        # movimento legado (chave: int(id legado) -> id local da capa). O
        # orquestrador injeta o mesmo `dados` em todos os módulos, então a
        # substituição reaproveita a capa que o aluguel já criou.
        self.mapa_capas_compartilhado = self.dados.setdefault(
            "mapa_capas_por_numero", {})
        self.capas_reaproveitadas = 0
        
        self.servicos_mestre = []
        self.service_itens_mestre = []
        self.movimentos_mestre = []
        self.movimento_itens_mestre = []
        self.itens_extras_mestre = []
        # Chaves (service_order_item_id, type_id) já materializadas nesta
        # execução — trava de idempotência da pivô de kits (o banco não tem
        # índice único).
        self._kits_emitidos = set()
        
        self.pedidos_pai_inseridos = set()
        self.equipamentos_alterados = []

        self.shipments_mestre = []
        self.shipment_movements_mestre = []
        self.shipment_items_mestre = []
        self.equipment_histories_mestre = []

    def limpar_tabelas_movimento(self):
        pass


    def buscar_ultimo_movimento_cte(self, lista_tombos: list, tipos_permitidos: tuple = (1,), situacoes_permitidas: tuple = (1, 15)) -> dict:
        """
        Busca o último movimento de um equipamento, filtrando por tipos específicos (ex: 1 para Aluguel, 5 para Substituição)
        e restrito apenas aos tombos que vieram do Parquet. Usa CTE (WITH) com ROW_NUMBER() para máxima performance.
        """
        if not lista_tombos: 
            return {}

        # Formatação segura para o SQL (Injeta as aspas e separa por vírgula)
        lista_tombos_sql = "(" + ", ".join([f"'{str(t).strip()}'" for t in lista_tombos]) + ")"
        tipos_sql = "(" + ", ".join(map(str, tipos_permitidos)) + ")"
        situacoes_sql = "(" + ", ".join(map(str, situacoes_permitidas)) + ")"

        query = f"""
            SELECT
                alq.id AS equipment_id,
                alq.numero AS tombo,
                tipo.nome AS tipo_nome,
                alq.situacao_id,
                mov.id,
                mov.data,
                mov.updated_at,
                mov.deleted_at,
                mov.tipo_id,
                mov.cliente_id,
                mov.usuario_id
            FROM aluguel_equipamentos alq
            INNER JOIN aluguel_movimento_itens movi ON alq.id = movi.equipamento_id
            INNER JOIN aluguel_movimento mov ON movi.movimento_id = mov.id
            INNER JOIN aluguel_clientes cli ON mov.cliente_id = cli.id
            INNER JOIN aluguel_tipos tipo ON alq.tipo_id = tipo.id
            WHERE mov.deleted_at IS NULL 
            AND alq.deleted_at IS NULL 
            AND alq.situacao_id IN {situacoes_sql}
            AND mov.tipo_id IN {tipos_sql}
            AND alq.numero IN {lista_tombos_sql}
            AND mov.id = (
                    -- 🆕 Substitui ROW_NUMBER() ... ordem = 1:
                    -- último movimento do equipamento (por data, desempate por id)
                    SELECT mov_x.id
                    FROM aluguel_movimento_itens movi_x
                    INNER JOIN aluguel_movimento mov_x ON mov_x.id = movi_x.movimento_id
                    WHERE movi_x.equipamento_id = alq.id
                    AND mov_x.deleted_at IS NULL
                    AND movi_x.deleted_at IS NULL
                    ORDER BY mov_x.data DESC, mov_x.id DESC
                    LIMIT 1
            )
        """
        
        # Executa no banco legado
        df_resultado = pd.read_sql(text(query), self.engine_legado)
        df_resultado['tombo_clean'] = df_resultado['tombo'].apply(limpar_codigo)

        dict_res = {}
        for _, row in df_resultado.iterrows():
            tombo_chave = row['tombo_clean']
            if tombo_chave:
                dict_res[tombo_chave] = {
                    'movimento': row.to_dict(),
                    'equipment_id': int(row['equipment_id']),
                    'data_dt': pd.to_datetime(row['data']) # A data real dita a regra
                }
        return dict_res

    def buscar_equipamentos_novo_por_tombo(self, lista_tombos: list) -> dict:

        if not lista_tombos:
            return {}

        tombos_formatados = [f"'{str(t).strip()}'" for t in lista_tombos]
        lista_tombos_sql = "(" + ", ".join(tombos_formatados) + ")"
        
        query = f"""
            SELECT 
                eq.id, 
                eq.number, 
                eq.name, 
                eq.last_movement_item_customer_id, 
                eq.deleted_at 
            FROM equipments eq 
            WHERE eq.number IN {lista_tombos_sql} AND eq.deleted_at IS NULL
        """
        
        df_resultado = pd.read_sql(text(query), self.engine_new)

        candidatos_por_tombo = {}
        for _, row in df_resultado.iterrows():
            tombo_chave = limpar_codigo(row['number'])
            if tombo_chave:
                candidatos_por_tombo.setdefault(tombo_chave, []).append(row)
        dict_res = {
            chave: int(selecionar_equipamento_por_tombo(
                candidatos,
                clientes_estoque_ref=self.dados.get("clientes_estoque_ref"))['id'])
            for chave, candidatos in candidatos_por_tombo.items()
        }
                
        return dict_res

    def calcular_saldo(
        self, contrato_item_id, recipient_id, equipment_id_ref, mov_date,
        item_servico_id_atual, fallback_contract_item_id=None, forcar_extra=False
    ):
        return 0, None, contrato_item_id

    def regras_item_contratos(
            self, csv_contract_id, csv_item_id, equipment_id_ref, recipient_id, dict_is_kit,
            abater_saldo=True, permitir_fallback_item=True, classe_forcada=None
        ):
            """
            Avalia Avulso, Kit e Excedente, e abate o saldo se necessário.
            Usado pelos scripts filhos (Aluguel, Substituição) para evitar duplicação de regras lógicas.

            ``classe_forcada`` vem das flags explícitas do Parquet
            (``IS_AVULSO``/``IS_EXTRA_KIT``): ``AVULSO``, ``KIT`` ou
            ``EXTRA_FALLBACK``. ``None`` mantém o fluxo heurístico atual.
            """
            contrato_id_res = None
            item_id_res = None
            is_avulso = False
            is_excedente = False
            is_kit = False
            teve_match_perfeito = False
            motivo_divergencia = None

            # 0. AVULSO declarado pela flag (contrato/item, se existirem, são ignorados)
            if classe_forcada == "AVULSO":
                return (
                    None, None, True, False, False, False,
                    "Equipamento marcado como AVULSO (flag IS_AVULSO). "
                    "Contrato/item do Parquet ignorados.",
                )

            # 1. REGRA DO AVULSO
            if csv_contract_id is None:
                is_avulso = True
                motivo_divergencia = "Equipamento sem contrato aplicável. Mantido como AVULSO."
                return contrato_id_res, item_id_res, is_avulso, is_kit, is_excedente, teve_match_perfeito, motivo_divergencia

            contrato_id_res = csv_contract_id
            type_id_atual = self.dados["dict_tipo_por_equipamento"].get(equipment_id_ref)
            eh_tipo_kit = dict_is_kit.get(type_id_atual, 0) == 1

            # 2. REGRA DO KIT (flag explícita > heurística do types.csv)
            if classe_forcada == "KIT_SEM_PAI":
                # Fase B: kit sem item hospedeiro é publicado como AVULSO e
                # contabilizado no relatório de exceções (nunca rejeita o
                # arquivo inteiro por uma linha ambígua).
                return (
                    None, None, True, False, False, False,
                    "KIT sem item hospedeiro (KIT_SEM_PAI): tratado como AVULSO.",
                )

            if classe_forcada == "KIT":
                # Fase B: o item hospedeiro vem do Parquet (o chamador o entrega
                # em ``csv_item_id``). Não usa "primeiro item do contrato" nem a
                # cascata de fallback, e não abate o saldo do item hospedeiro.
                item_id_res = csv_item_id
                if item_id_res is not None:
                    is_kit = True
                    motivo_divergencia = (
                        "Equipamento marcado como KIT (flag IS_EXTRA_KIT) atrelado ao "
                        "item hospedeiro informado no Parquet (imune a saldo)."
                    )
                    return contrato_id_res, item_id_res, is_avulso, is_kit, is_excedente, teve_match_perfeito, motivo_divergencia
                # Compatibilidade com arquivo antigo: sem item hospedeiro no
                # Parquet, mantém o atrelamento ao primeiro item do contrato.
                item_id_res = self.dados.get("dict_primeiro_item_por_contrato", {}).get(contrato_id_res)
                if item_id_res is not None:
                    is_kit = True
                    return (
                        contrato_id_res, item_id_res, is_avulso, is_kit, is_excedente,
                        teve_match_perfeito,
                        "Equipamento KIT sem item hospedeiro no Parquet; atrelado ao "
                        "primeiro item do contrato (compatibilidade de arquivo antigo).",
                    )
                # Flag de kit sem nenhum item vinculável: excedente forçado.
                return (
                    contrato_id_res, None, False, False, True, False,
                    "Contrato sem itens vinculáveis; KIT forçado para EXCEDENTE.",
                )

            if classe_forcada is None and eh_tipo_kit and csv_item_id is None:
                item_id_res = self.dados.get("dict_primeiro_item_por_contrato", {}).get(contrato_id_res)
                if item_id_res is not None:
                    is_kit = True
                    motivo_divergencia = (
                        "Equipamento é KIT e não foi atrelado a um item no Parquet. "
                        "Regra de KIT aplicada (imune a saldo, atrelado ao primeiro item do contrato)."
                    )
                    return contrato_id_res, item_id_res, is_avulso, is_kit, is_excedente, teve_match_perfeito, motivo_divergencia
                # Heurística do types.csv sem primeiro item: mantém o kit sem
                # item, como no comportamento anterior (não cai no fallback).
                return (
                    contrato_id_res, None, False, True, False, False,
                    "Equipamento é KIT, mas o contrato não tem item vinculável.",
                )

            # 3. REGRA NORMAL, EXTRA (fallback) OU EXCEDENTE
            if classe_forcada == "EXTRA_FALLBACK":
                item_id_res = None
                motivo_divergencia = (
                    "Item extra por fallback (flag IS_EXTRA_KIT=Não). "
                    "Heurística de kit do types.csv ignorada."
                )
            else:
                item_id_res = csv_item_id
                if item_id_res is not None:
                    teve_match_perfeito = True

            if item_id_res is None and permitir_fallback_item and (
                classe_forcada is None or classe_forcada == "EXTRA_FALLBACK"
            ):
                # Fallback em Cascata
                item_id_res = next((info['id'] for chave, info in self.dados["dict_contrato_item_por_chave"].items() if chave[1] == contrato_id_res), None)
                if not item_id_res:
                    item_id_res = next((info['id'] for chave, info in self.dados["dict_contrato_item_aluguel_por_chave"].items() if chave[1] == contrato_id_res), None)
                if not item_id_res:
                    item_id_res = self.dados["dict_primeiro_item_por_cliente"].get(recipient_id)

                if classe_forcada is None and not motivo_divergencia:
                    motivo_divergencia = "ID do Item ausente no Parquet. Fallback aplicado para o primeiro item disponível."
            elif item_id_res is None and classe_forcada is None and not permitir_fallback_item:
                if not motivo_divergencia:
                    motivo_divergencia = "Sem item de contrato compatível; item não vinculado."

            if item_id_res is not None:
                item_id_res_int = int(item_id_res)
                saldo_atual = self.dados["saldos_por_id"].get(item_id_res_int, 0)

                # Ativador da Regra do Excedente
                if saldo_atual <= 0:
                    is_excedente = True
                    if not motivo_divergencia:
                        motivo_divergencia = "Item de contrato atrelado está com saldo zerado/negativo. Regra do EXCEDENTE aplicada."
                    elif "EXCEDENTE" not in motivo_divergencia:
                        motivo_divergencia += " Item sem saldo: EXCEDENTE aplicado."
                else:
                    # Abate o Saldo Globalmente
                    if abater_saldo:
                        self.dados["saldos_por_id"][item_id_res_int] = saldo_atual - 1
                        if hasattr(self, 'saldos_modificados'):
                            self.saldos_modificados.add(item_id_res_int)
            else:
                if classe_forcada == "EXTRA_FALLBACK" and permitir_fallback_item:
                    is_excedente = True
                    motivo_divergencia = "Contrato sem itens vinculáveis. Extra por fallback forçado para EXCEDENTE."
                elif classe_forcada is None and permitir_fallback_item:
                    is_excedente = True
                    motivo_divergencia = "Contrato sem itens vinculáveis no banco. Forçado para EXCEDENTE."

            return contrato_id_res, item_id_res, is_avulso, is_kit, is_excedente, teve_match_perfeito, motivo_divergencia

    def registrar_movimento(
        self, id_final: int,
        recipient_id: int,
        cliente_final_address_id: int,
        usuario_id: int,
        mov_date: str,
        deleted_at_mov: str,
        contrato_id: int,
        organization_id: int,
        contrato_item_id: int,
        equipment_id_ref: int,
        tipo_movimento_id: int,
        status_shipment: int,
        operation_type: str,
        status_equipment_id: int,
        history_reason: str,
        type_id_ref: int = None,
        product_id_ref: int = None,
        alias_item: str = None,
        alias_movimento: str = None,
        details_capa: str = "Processo de Migração",
        details_item: str = None,
        fallback_contract_item_id: int = None,
        forcar_extra: bool = False,
        is_exchange: bool = False,
        consumir_saldo: bool = True,
        is_kit_override: bool = None,
        type_id_override: int = None,
        forcar_atualizacao_parque: bool = False,
        equipment_id_item: int = None,
        historico_adicional: tuple = None,
    ):
        # ``equipment_id_item`` permite separar as duas pontas da substituição:
        # o item do movimento guarda o substituto (novo) e o item da requisição
        # guarda o equipamento substituído (antigo), que é o que a tela chama
        # de "Equipamento para retorno".
        # ``historico_adicional`` = (equipment_id, status_id, reason) grava o
        # histórico da outra ponta usando o mesmo item do movimento.
        
        # Blindagem para usuarios inexistentes
        if hasattr(self, 'usuarios_validos') and usuario_id in self.usuarios_validos:
            usuario_seguro = usuario_id
        else:
            usuario_seguro = 1
        
        # O `number` da capa é o id do movimento no legado. Dois módulos podem
        # tratar o MESMO movimento legado (ex.: ALUGUEL e SUBSTITUIÇÃO FASE 1
        # reconstruindo o aluguel histórico). Nesse caso a segunda chamada
        # reaproveita a capa já criada em vez de gerar `movements.number`
        # duplicado — os itens novos entram na capa existente.
        criar_capa = (
            id_final not in self.mapa_ids_capa
            and int(id_final) not in self.mapa_capas_compartilhado
        )
        if id_final not in self.mapa_ids_capa:
            reaproveitada = self.mapa_capas_compartilhado.get(int(id_final))
            if reaproveitada is not None:
                self.mapa_ids_capa[id_final] = reaproveitada["id"]
                self.capas_reaproveitadas += 1
            else:
                novo_id_capa = self.so_capa_id_counter
                self.so_capa_id_counter += 1
                self.mapa_ids_capa[id_final] = novo_id_capa
                self.mapa_capas_compartilhado[int(id_final)] = {
                    "id": novo_id_capa,
                    "itens": {},
                }

        if criar_capa:
            # 1️⃣ CAPAS PAI (Service Order + Movement)
            self.servicos_mestre.append({
                "id": novo_id_capa,
                "status_id": 3,
                "movement_type_id": tipo_movimento_id,
                "contract_id": contrato_id,
                "user_id": usuario_seguro,
                "destination_order_id": None,
                "mode_transport_id": 1,
                "organization_id": organization_id,
                "recipient_customer_id": recipient_id,
                "deadline": mov_date,
                "details": details_capa,
                "situation": "APPROVED",
                "changed_by": usuario_seguro,
                "created_at": mov_date,
                "updated_at": mov_date,
                "deleted_at": deleted_at_mov
            })
            self.movimentos_mestre.append({
                "id": novo_id_capa,
                "number": id_final,
                "movement_date": mov_date,
                "service_order_id": novo_id_capa,
                "recipient_customer_id": recipient_id,
                "migrate_customer_id": None,
                "organization_id": organization_id,
                "status_id": 3,
                "created_by": usuario_seguro,
                "details": details_capa,
                "created_at": mov_date,
                "updated_at": mov_date,
                "deleted_at": deleted_at_mov
            })
            self.pedidos_pai_inseridos.add(id_final)

        id_capa_atual = self.mapa_ids_capa[id_final]

        # Um equipamento aparece no máximo uma vez por capa (invariante do
        # legado). Se a capa foi reaproveitada de outro módulo e este
        # equipamento já tem item nela, devolve os ids existentes em vez de
        # duplicar o item/o histórico.
        registro_capa = self.mapa_capas_compartilhado.setdefault(
            int(id_final), {"id": int(id_capa_atual), "itens": {}})
        itens_da_capa = registro_capa.setdefault("itens", {})
        if equipment_id_ref is not None:
            existente = itens_da_capa.get(int(equipment_id_ref))
            if existente is not None:
                return int(id_capa_atual), existente[0], existente[1]

        # 2️⃣ GATILHO DE SALDO E EXTRAS
        item_servico_id_atual = self.so_item_id_counter
        self.so_item_id_counter += 1
        
        if is_kit_override:
            # Fase B: o item de OS do próprio kit é o PORTADOR. Recebe o item
            # hospedeiro como contract_item_id, is_extra=1 e (logo abaixo) a
            # linha da pivô `service_order_item_extra_equipments`. Não passa por
            # `calcular_saldo` e não abate saldo do item hospedeiro.
            is_extra_flag = True
            is_exchange = False
            extra_id_atual = None  # preenchido após validar o item hospedeiro
            contrato_item_id_resolvido = (
                int(contrato_item_id)
                if contrato_item_id is not None and pd.notna(contrato_item_id)
                else None
            )
        elif tipo_movimento_id == 7 or not consumir_saldo:
            is_extra_flag = False
            extra_id_atual = None
            contrato_item_id_resolvido = (
                int(contrato_item_id)
                if contrato_item_id is not None and pd.notna(contrato_item_id)
                else None
            )
        else:
            if is_kit_override is None and type_id_override is None:
                is_extra_flag, extra_id_atual, contrato_item_id_resolvido = self.calcular_saldo(
                    contrato_item_id, recipient_id, equipment_id_ref, mov_date,
                    item_servico_id_atual, fallback_contract_item_id, forcar_extra
                )
            else:
                is_extra_flag, extra_id_atual, contrato_item_id_resolvido = self.calcular_saldo(
                    contrato_item_id, recipient_id, equipment_id_ref, mov_date,
                    item_servico_id_atual, fallback_contract_item_id, forcar_extra,
                    is_kit_override=is_kit_override,
                    type_id_override=type_id_override
                )

        # Última proteção comum a aluguel, substituição e reserva: movimentos
        # históricos também podem carregar item_ids de outra versão do banco.
        # Nunca persistir contract_item_id sem confirmar que existe.
        if contrato_item_id_resolvido is not None:
            item_id_validado = limpar_valor_inteiro(contrato_item_id_resolvido)
            item_info = self.dados.get('dict_item_por_id', {}).get(item_id_validado)
            if item_info is None:
                item_fallback = self.dados.get('dict_primeiro_item_por_contrato', {}).get(
                    int(contrato_id) if contrato_id is not None and pd.notna(contrato_id) else None
                )
                fallback_info = self.dados.get('dict_item_por_id', {}).get(
                    limpar_valor_inteiro(item_fallback)
                ) if item_fallback is not None else None
                if fallback_info and (
                    contrato_id is None or fallback_info['contract_id'] == int(contrato_id)
                ):
                    contrato_item_id_resolvido = int(item_fallback)
                    if details_item:
                        details_item = f"{details_item} (item legado inválido; fallback aplicado)"
                    else:
                        details_item = "Item de contrato legado inválido; fallback aplicado"
                else:
                    contrato_item_id_resolvido = None
                    if details_item:
                        details_item = f"{details_item} (item legado não localizado)"
                    else:
                        details_item = "Item de contrato legado não localizado"
            elif contrato_id is not None and item_info['contract_id'] != int(contrato_id):
                contrato_item_id_resolvido = None
                if details_item:
                    details_item = f"{details_item} (item não pertence ao contrato informado)"
                else:
                    details_item = "Item não pertence ao contrato informado"

        refs_equip = self.dados.get("dict_refs_por_equipamento", {}).get(int(equipment_id_ref), {})
        type_id_resolvido = type_id_ref if type_id_ref is not None else refs_equip.get('type_id')
        product_id_resolvido = product_id_ref if product_id_ref is not None else refs_equip.get('product_id')

        # Fase B: materializa a pivô do kit só depois de o item hospedeiro ter
        # passado pela validação acima (evita pivô com contract_item_id inválido,
        # que violaria a FK). Chave natural (service_order_item_id, type_id):
        # como o item de OS é novo a cada chamada, a linha não se repete.
        if is_kit_override and contrato_item_id_resolvido is not None:
            chave_pivo = (item_servico_id_atual, int(type_id_override))
            if chave_pivo not in self._kits_emitidos:
                self._kits_emitidos.add(chave_pivo)
                extra_id_atual = self.extra_id_counter
                self.extra_id_counter += 1
                self.itens_extras_mestre.append({
                    "id": extra_id_atual,
                    "service_order_item_id": item_servico_id_atual,
                    "contract_item_id": contrato_item_id_resolvido,
                    "type_id": int(type_id_override),
                    "quantity": 1,
                    "fulfilled_quantity": 0,
                    "removed_quantity": 0,
                    "created_at": mov_date,
                    "updated_at": mov_date,
                    "deleted_at": None,
                })
        elif is_kit_override:
            # Sem item hospedeiro válido não há pivô: não marca is_extra, para
            # não deixar `is_extra=1` sem pivô (check de integridade).
            is_extra_flag = False


        # 3️⃣ SERVICE ORDER ITEM
        txt_detalhe_final = details_item if details_item else ("Item Extra (Saldo do Item de Contrato Esgotado)" if is_extra_flag else None)
        if is_kit_override and contrato_item_id_resolvido is not None:
            txt_detalhe_final = (
                f"Equipamento Kit (item portador: {contrato_item_id_resolvido})")

        # ROTEAMENTO DE MODELO VS. FÍSICO (Service Order Item)
        if operation_type == 'ALUGUEL':
            # Aluguel é guiado APENAS pelo contract_item_id. O resto fica nulo.
            equip_id_mov_item = None
            type_mov_item = None
            prod_id_item = None
            
        elif operation_type == 'RESERVA':
            # Reserva segura a categoria da máquina (Type). O resto fica nulo.
            equip_id_mov_item = None
            type_mov_item = type_id_resolvido
            prod_id_item = None
            
        else:
            # Devolução, Substituição (e Avulso): exigem a máquina física exata
            # (Equipment). Na substituição unificada o item da requisição é o
            # equipamento substituído (antigo) e o item do movimento é o
            # substituto (novo).
            equip_id_mov_item = (
                equipment_id_item if equipment_id_item is not None
                else equipment_id_ref
            )
            type_mov_item = None
            prod_id_item = None

        self.service_itens_mestre.append({
            "id": item_servico_id_atual,
            "status_id": 3,
            "service_order_id": id_capa_atual,
            "department_id": 2,
            "movement_type_id": tipo_movimento_id,
            "contract_item_id": contrato_item_id_resolvido,
            "alias": alias_item,
            "equipment_id": equip_id_mov_item,
            "type_id": type_mov_item,
            "product_id": prod_id_item,
            "is_exchange": is_exchange,
            "is_extra": is_extra_flag,
            "quantity_product": None,
            "fulfilled_quantity_product": 0,
            "quantity": 1, "details": txt_detalhe_final,
            "address_id": cliente_final_address_id,
            "location_id": None,
            "created_at": mov_date,
            "updated_at": mov_date,
            "deleted_at": deleted_at_mov
        })

        # 4️⃣ MOVEMENT ITEM
        item_mov_id_atual = self.mov_item_id_counter
        self.mov_item_id_counter += 1
        self.movimento_itens_mestre.append({
            "id": item_mov_id_atual,
            "movement_id": id_capa_atual,
            "movement_type_id": tipo_movimento_id,
            "service_order_item_id": item_servico_id_atual,
            "equipment_id": equipment_id_ref,
            "extra_id": extra_id_atual,
            "status_id": 3,                           
            "product_item_id": None,
            "alias": alias_movimento,
            "old_organization_id": None,
            "new_organization_id": organization_id,
            "operation_type": operation_type,
            "confirmed_at": None,
            "confirmed_by": None,
            "created_at": mov_date,
            "updated_at": mov_date,
            "deleted_at": deleted_at_mov
        })
        if equipment_id_ref is not None:
            itens_da_capa[int(equipment_id_ref)] = (
                item_servico_id_atual, item_mov_id_atual)

        # 5️⃣ SHIPMENTS
        ship_id_atual = self.shipment_id_counter
        self.shipment_id_counter += 1
        
        self.shipments_mestre.append({
            "id": ship_id_atual,
            "status_id": status_shipment,
            "created_by": usuario_seguro,
            "created_at": mov_date,
            "updated_at": mov_date,
            "deleted_at": deleted_at_mov
        })
        
        shipment_item_id_atual = self.shipment_item_id_counter
        self.shipment_items_mestre.append({
            "id": self.shipment_item_id_counter,
            "shipment_id": ship_id_atual,
            "status_id": status_shipment,
            "movement_item_id": item_mov_id_atual,
            "volume_id": None,
            "details": f"Guia de transporte (Operação: {operation_type})",
            "address_id": cliente_final_address_id,
            # A data é DATE no banco; ao gravar o timestamp do movimento,
            # o MySQL preserva a data correspondente. Guias não entregues
            # continuam sem delivery_date.
            "delivery_date": mov_date if status_shipment == 2 else None,
            'created_at': mov_date,
            'updated_at': mov_date
        })
        self.shipment_item_id_counter += 1

        self.shipment_movements_mestre.append({
            "shipment_id": ship_id_atual,
            "movement_id": id_capa_atual
        })

        # ==============================================================================
        # 🛡️ ESCUDO CRONOLÓGICO (Proteção do Parque Físico)
        # ==============================================================================
        ultimo_mov_conhecido = self.dados.get("dict_ultimo_mov_equip", {}).get(int(equipment_id_ref))
        if forcar_atualizacao_parque or ultimo_mov_conhecido is None or int(id_final) >= int(ultimo_mov_conhecido):
            self.equipamentos_alterados.append({
                "e_id": int(equipment_id_ref),
                "mov_item_id": int(item_mov_id_atual),
                "addr_id": int(cliente_final_address_id) if cliente_final_address_id else None
            })

        # ==============================================================================
        # 6️⃣ HISTÓRICO DO EQUIPAMENTO
        # ==============================================================================
        self.equipment_histories_mestre.append({
            "equipment_id": equipment_id_ref, 
            "status_id": status_equipment_id, 
            "occurred_at": mov_date, 
            "movement_item_id": item_mov_id_atual,
            "service_order_item_id": item_servico_id_atual, 
            "contract_item_id": contrato_item_id_resolvido, 
            "shipment_item_id": shipment_item_id_atual,
            "is_conversion": 0, 
            "reason": history_reason, 
            "user_id": usuario_seguro
        })

        if historico_adicional is not None:
            equipamento_extra, status_extra, motivo_extra = historico_adicional
            if equipamento_extra is not None:
                self.equipment_histories_mestre.append({
                    "equipment_id": int(equipamento_extra),
                    "status_id": int(status_extra),
                    "occurred_at": mov_date,
                    "movement_item_id": item_mov_id_atual,
                    "service_order_item_id": item_servico_id_atual,
                    "contract_item_id": contrato_item_id_resolvido,
                    "shipment_item_id": shipment_item_id_atual,
                    "is_conversion": 0,
                    "reason": motivo_extra,
                    "user_id": usuario_seguro,
                })

        return id_capa_atual, item_servico_id_atual, item_mov_id_atual

    # ==========================================================================
    # 1. PERSISTÊNCIA DE NOVOS REGISTROS (INSERT EM MASSA)
    # ==========================================================================
    def salvar_movimentos_banco(self):
        print(f"\n🚀 Persistindo capas e itens de movimento no MySQL...")
        with self.engine_new.begin() as conn:
            # Sanity check final para registros montados por caminhos legados
            # (por exemplo, as fases históricas da substituição), que podem
            # não ter passado pelo validador do Parquet.
            item_ids_validos = {
                int(row[0]) for row in conn.execute(text("SELECT id FROM contract_items"))
            }
            itens_sem_fk = set()
            for item in self.service_itens_mestre:
                raw_id = item.get('contract_item_id')
                if raw_id is None or pd.isna(raw_id):
                    continue
                item_id = limpar_valor_inteiro(raw_id)
                if item_id not in item_ids_validos:
                    itens_sem_fk.add(item_id)
                    item['contract_item_id'] = None
                    detail = item.get('details')
                    aviso = f"Item de contrato legado {item_id} não encontrado; vínculo removido"
                    item['details'] = f"{detail}; {aviso}" if detail else aviso

            for history in self.equipment_histories_mestre:
                raw_id = history.get('contract_item_id')
                if raw_id is not None and pd.notna(raw_id):
                    item_id = limpar_valor_inteiro(raw_id)
                    if item_id not in item_ids_validos:
                        history['contract_item_id'] = None

            if itens_sem_fk:
                print(
                    f"⚠️ {len(itens_sem_fk)} IDs de contract_item inexistentes foram "
                    "desvinculados dos itens de movimento para respeitar a FK. "
                    f"Amostra: {sorted(itens_sem_fk)[:20]}"
                )

            enderecos_validos = {
                int(row[0]) for row in conn.execute(text("SELECT id FROM addresses"))
            }
            enderecos_invalidos = set()
            enderecos_invalidos |= sanitizar_address_ids_invalidos(
                self.service_itens_mestre, enderecos_validos
            )
            enderecos_invalidos |= sanitizar_address_ids_invalidos(
                self.shipment_items_mestre, enderecos_validos
            )
            enderecos_invalidos |= sanitizar_address_ids_invalidos(
                self.equipamentos_alterados, enderecos_validos, campo="addr_id"
            )

            if enderecos_invalidos:
                print(
                    f"⚠️ {len(enderecos_invalidos)} IDs de endereço inexistentes foram "
                    "desvinculados para respeitar a FK `addresses`. "
                    f"Amostra: {sorted(enderecos_invalidos)[:20]}"
                )

            if self.servicos_mestre: pd.DataFrame(self.servicos_mestre).to_sql("service_orders", con=conn, if_exists="append", index=False)
            if self.service_itens_mestre: pd.DataFrame(self.service_itens_mestre).to_sql("service_order_items", con=conn, if_exists="append", index=False)
            if self.movimentos_mestre: pd.DataFrame(self.movimentos_mestre).to_sql("movements", con=conn, if_exists="append", index=False)
            if self.movimento_itens_mestre: pd.DataFrame(self.movimento_itens_mestre).to_sql("movement_items", con=conn, if_exists="append", index=False)
            if self.itens_extras_mestre: pd.DataFrame(self.itens_extras_mestre).to_sql("service_order_item_extra_equipments", con=conn, if_exists="append", index=False)
            if self.shipments_mestre: pd.DataFrame(self.shipments_mestre).to_sql("shipments", con=conn, if_exists="append", index=False)
            if self.shipment_movements_mestre: pd.DataFrame(self.shipment_movements_mestre).to_sql("shipment_movements", con=conn, if_exists="append", index=False)
            if self.shipment_items_mestre: pd.DataFrame(self.shipment_items_mestre).to_sql("shipment_items", con=conn, if_exists="append", index=False)
            if self.equipment_histories_mestre: pd.DataFrame(self.equipment_histories_mestre).to_sql("equipment_history", con=conn, if_exists="append", index=False)

            # ==========================================================================
            # CRIAÇÃO DE VOLUMES PARA MOVIMENTOS DE MIGRAÇÃO
            # ==========================================================================
            if self.movimento_itens_mestre:
                print("   📦 Criando volumes para movimentos de migração...")
                # Mapear movement_id -> lista de movement_item_ids e
                # movement_item_id -> item (para replicar o equipamento/insumo
                # no item do volume).
                mov_to_items = {}
                itens_por_id = {}
                for item in self.movimento_itens_mestre:
                    mov_id = item.get('movement_id')
                    item_id = item.get('id')
                    if mov_id and item_id:
                        mov_to_items.setdefault(int(mov_id), []).append(int(item_id))
                        itens_por_id[int(item_id)] = item

                def item_de_volume(volume_id, movement_item_id):
                    return montar_item_volume(
                        volume_id,
                        itens_por_id.get(int(movement_item_id), {}),
                        movement_item_id,
                        self.now,
                    )

                # Criar volumes
                volumes_batch = []
                volume_items_batch = []
                volume_id_counter = 1

                # Buscar próximo ID disponível para volumes
                max_vol = conn.execute(text("SELECT COALESCE(MAX(id), 0) FROM volumes")).scalar()
                volume_id_counter = max_vol + 1

                capas_novas = set()
                for mov in self.movimentos_mestre:
                    mov_id = mov.get('id')
                    if mov_id is None:
                        continue
                    capas_novas.add(int(mov_id))
                    if mov_id in mov_to_items and mov_to_items[mov_id]:
                        volume_id = volume_id_counter
                        volume_id_counter += 1

                        volumes_batch.append({
                            "id": volume_id,
                            "movement_id": int(mov_id),
                            "name": f"MIGRACAO {mov_id}",
                            "code": f"MIG-{mov_id}",
                            "shipped": 0,
                            "created_at": mov.get('created_at', self.now),
                            "updated_at": mov.get('updated_at', self.now)
                        })

                        for mi_id in mov_to_items[mov_id]:
                            volume_items_batch.append(
                                item_de_volume(volume_id, mi_id)
                            )

                # Itens que entraram em capas REAPROVEITADAS de outro módulo
                # (ex.: aluguel histórico da substituição): a capa e o volume
                # já existem, então só anexamos os itens novos ao volume dela.
                reaproveitadas = [mid for mid in mov_to_items if mid not in capas_novas]
                if reaproveitadas:
                    volumes_existentes = {}
                    consulta = text(
                        "SELECT id, movement_id FROM volumes WHERE movement_id IN :ids"
                    ).bindparams(sa.bindparam("ids", expanding=True))
                    for vol_id, mov_id in conn.execute(consulta, {"ids": reaproveitadas}):
                        volumes_existentes.setdefault(int(mov_id), int(vol_id))

                    for mov_id in reaproveitadas:
                        volume_id = volumes_existentes.get(mov_id)
                        if volume_id is None:
                            volume_id = volume_id_counter
                            volume_id_counter += 1
                            volumes_batch.append({
                                "id": volume_id,
                                "movement_id": int(mov_id),
                                "name": f"MIGRACAO {mov_id}",
                                "code": f"MIG-{mov_id}",
                                "shipped": 0,
                                "created_at": self.now,
                                "updated_at": self.now
                            })
                        for mi_id in mov_to_items[mov_id]:
                            volume_items_batch.append(
                                item_de_volume(volume_id, mi_id)
                            )

                if volumes_batch:
                    conn.execute(text("""
                        INSERT INTO volumes (id, movement_id, name, code, shipped, created_at, updated_at)
                        VALUES (:id, :movement_id, :name, :code, :shipped, :created_at, :updated_at)
                    """), volumes_batch)
                    print(f"      ✅ {len(volumes_batch)} volumes criados")

                if volume_items_batch:
                    conn.execute(text("""
                        INSERT INTO volume_items (volume_id, equipment_id, product_item_id, movement_item_id, quantity, created_at, updated_at)
                        VALUES (:volume_id, :equipment_id, :product_item_id, :movement_item_id, :quantity, :created_at, :updated_at)
                    """), volume_items_batch)
                    print(f"      ✅ {len(volume_items_batch)} itens de volume criados")

        # Clientes internos de estoque/base não existem no refatorado: seus
        # equipamentos alugados precisam voltar como DISPONÍVEL PARA LOCAÇÃO.
        liberar_equipamentos_clientes_estoque(self.engine_new, self.engine_legado)

        print(f"--- 🏁 Resumo {self.__class__.__name__} ---")
        print(f"📦 Capas Pais Criadas: {len(self.servicos_mestre)}")
        if self.capas_reaproveitadas:
            print(f"♻️ Capas reaproveitadas de outro módulo: {self.capas_reaproveitadas}")
        print(f"📦 Itens Criados: {len(self.service_itens_mestre)}")
        print(f"📦 Itens Extras Inseridos: {len(self.itens_extras_mestre)}")
        print(f"📦 Histórico do Equipamento Criado: {len(self.equipment_histories_mestre)}")

    # ==========================================================================
    # 2. ATUALIZAÇÃO DO PARQUE FÍSICO (UPDATE EM MASSA)
    # ==========================================================================
    def atualizar_equipamentos_banco(self, id_status_equipamento: int, lista_dicionarios: list):
            if not lista_dicionarios:
                return
    
            print(f"\n🚀 Atualizando status, LAST_MOVEMENT_ITEM e ENDEREÇO em {len(lista_dicionarios)} equipamentos...")
            with self.engine_new.begin() as conn:
                updates = []
                for item in lista_dicionarios:
                    if isinstance(item, dict) and "e_id" in item:
                        updates.append({
                            "e_id": item["e_id"], 
                            "s_id": int(id_status_equipamento), 
                            "mov_item_id": item.get("mov_item_id"),
                            "addr_id": item.get("addr_id")
                        })
                    else:
                        for e_id, mov_item_id in item.items():
                            updates.append({
                                "e_id": int(e_id), 
                                "s_id": int(id_status_equipamento), 
                                "mov_item_id": int(mov_item_id) if pd.notna(mov_item_id) else None,
                                "addr_id": None
                            })
    
                conn.execute(
                    text("""
                        UPDATE equipments 
                        SET status_id = :s_id, 
                            last_movement_item_customer_id = :mov_item_id, 
                            address_id = COALESCE(:addr_id, address_id) 
                        WHERE id = :e_id
                          AND deleted_at IS NULL
                    """),
                    updates
                )
            print("   ✅ Atualização de equipamentos concluída.")
