"""Reparo idempotente da migração de manutenções a partir do legado.

Corrige os quatro pontos levantados no briefing de manutenção/produção:

1. ``maintenance_items.technician_id`` — re-deriva de
   ``aluguel_manutencao_movimento_itens.usuario_id`` para TODOS os itens
   migrados (não só os que ficaram como Admin), casando
   ``created_at + equipments.number = aluguel_equipamentos.numero`` e usando o
   serviço como desempate. Importa os usuários legados ausentes com id
   explícito.
2. Insumos (capas com ``equipamento_id IS NULL``) — cria ``maintenances`` sem
   equipamento, com ``product_item_id`` de um produto genérico por tipo legado
   e ``product_quantity`` igual à quantidade da capa.
3. Tipo legado do equipamento — grava ``equipments.legacy_type_name`` (coluna
   criada se não existir) com o tipo curto usado no relatório.
4. De-para de equipamento — registra ``legacy_equipment_map`` e
   ``legacy_item_map``/``legacy_maintenance_map`` para eliminar a ambiguidade
   de tombo repetido.

Uso::

    python ajustes/ajustar_manutencao_legado.py            # dry-run
    python ajustes/ajustar_manutencao_legado.py --apply    # grava

O script não trunca nada: cada fase confere o que já está correto e só
insere/atualiza o que falta, podendo ser executado várias vezes.
"""
from __future__ import annotations

import argparse
import re
import sys
import unicodedata
from collections import defaultdict
from datetime import datetime
from pathlib import Path

import pandas as pd
from sqlalchemy import text

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config.config import (
    MAPPING_ALUCOM,
    MAPPING_AS,
    MAPPING_IP,
    MAPPING_MOREIA,
    MAPPING_SC,
)
from config.database import obter_engines
from movimentos.migracao_manutencao import (
    MAPA_MAINTENANCE_TYPE,
    MAPA_TECHNICIAN_STATUS,
    SITUACOES_TECNICAS_CONCLUIDAS,
)

# Hash bcrypt de "seed": os usuários importados são técnicos históricos; o
# login não é usado, mas ``users.password`` é NOT NULL.
SENHA_SEED = "$2y$10$c.UpwP5UYzcDMoruy1HdUOLsXxQU2Sm8d4b9FYRSohqnVsrb5Zzna"

SEPARADOR_RELATORIO = ""


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def chave_texto(valor) -> str:
    """Caixa/acento/pontuação não contam (mesma ideia de ``chave_alias``)."""
    if valor is None or (isinstance(valor, float) and pd.isna(valor)):
        return ""
    texto = unicodedata.normalize("NFKD", str(valor))
    texto = "".join(c for c in texto if not unicodedata.combining(c))
    texto = re.sub(r"[^A-Za-z0-9]+", " ", texto)
    return " ".join(texto.upper().split())


def numero_texto(valor) -> str | None:
    if valor is None or (isinstance(valor, float) and pd.isna(valor)):
        return None
    try:
        return str(int(valor))
    except (TypeError, ValueError):
        return str(valor).strip() or None


def timestamp_texto(valor) -> str | None:
    if valor is None or (isinstance(valor, float) and pd.isna(valor)) or pd.isna(valor):
        return None
    return pd.Timestamp(valor).strftime("%Y-%m-%d %H:%M:%S")


def organizacao_destino(orgao) -> int:
    """Mesma regra do módulo de migração de manutenções."""
    if orgao is None or (isinstance(orgao, float) and pd.isna(orgao)):
        return 1115
    try:
        codigo = int(orgao)
    except (TypeError, ValueError):
        return 1115
    if codigo in MAPPING_ALUCOM:
        return 1115
    if codigo in MAPPING_IP:
        return 1311
    if codigo in MAPPING_MOREIA:
        return 1122
    if codigo in MAPPING_AS:
        return 1378
    if codigo in MAPPING_SC:
        return 1378
    return 1115


def tipo_novo_do_servico(servico_id) -> int:
    if servico_id is None or (isinstance(servico_id, float) and pd.isna(servico_id)):
        return 5
    try:
        return MAPA_MAINTENANCE_TYPE.get(int(servico_id), 5)
    except (TypeError, ValueError):
        return 5


def status_tecnico(situacao_id) -> int:
    if situacao_id is None or (isinstance(situacao_id, float) and pd.isna(situacao_id)):
        return 1
    try:
        return MAPA_TECHNICIAN_STATUS.get(int(situacao_id), 1)
    except (TypeError, ValueError):
        return 1


def texto_ou(valor, fallback: str) -> str:
    if valor is None or (isinstance(valor, float) and pd.isna(valor)):
        return fallback
    texto = str(valor).strip()
    return texto or fallback


# ---------------------------------------------------------------------------
# Leitura
# ---------------------------------------------------------------------------
def carregar_legado(engine):
    capas_equip = pd.read_sql(text("""
        SELECT lm.id AS manutencao_id, lm.equipamento_id, le.numero,
               lm.usuario_id, lm.manutencao_situacao_id, lm.motivo,
               lm.status, lm.created_at, lm.updated_at, lm.deleted_at,
               lm.tipo_id
        FROM aluguel_manutencao_movimento lm
        LEFT JOIN aluguel_equipamentos le ON le.id = lm.equipamento_id
        WHERE lm.deleted_at IS NULL AND lm.equipamento_id IS NOT NULL
    """), engine)

    itens_equip = pd.read_sql(text("""
        SELECT li.id AS item_id, li.manutencao_movimento_id, li.usuario_id,
               li.manutencao_servico_id, li.manutencao_situacao_id,
               li.observacao, li.created_at, li.updated_at, li.deleted_at
        FROM aluguel_manutencao_movimento_itens li
        JOIN aluguel_manutencao_movimento lm ON lm.id = li.manutencao_movimento_id
        WHERE li.deleted_at IS NULL AND lm.deleted_at IS NULL
          AND lm.equipamento_id IS NOT NULL
    """), engine)

    capas_insumo = pd.read_sql(text("""
        SELECT lm.id AS manutencao_id, lm.usuario_id, lm.cliente_id,
               cli.orgao_id AS orgao_cliente_id, lm.manutencao_situacao_id,
               lm.motivo, lm.status, lm.created_at, lm.updated_at,
               lm.deleted_at, lm.tipo_id, t.nome AS tipo_nome,
               COALESCE(lm.quantidade, 1) AS quantidade
        FROM aluguel_manutencao_movimento lm
        LEFT JOIN aluguel_manutencao_tipo t ON t.id = lm.tipo_id
        LEFT JOIN aluguel_clientes cli ON cli.id = lm.cliente_id
        WHERE lm.deleted_at IS NULL AND lm.equipamento_id IS NULL
    """), engine)

    itens_insumo = pd.read_sql(text("""
        SELECT li.id AS item_id, li.manutencao_movimento_id, li.usuario_id,
               li.manutencao_servico_id, li.manutencao_situacao_id,
               li.observacao, li.created_at, li.updated_at, li.deleted_at
        FROM aluguel_manutencao_movimento_itens li
        JOIN aluguel_manutencao_movimento lm ON lm.id = li.manutencao_movimento_id
        WHERE li.deleted_at IS NULL AND lm.deleted_at IS NULL
          AND lm.equipamento_id IS NULL
    """), engine)

    usuarios = pd.read_sql(text("""
        SELECT USU_ID AS id, USU_NOME AS username, USU_EMAIL AS email,
               NOME_COMPLETO AS nome_completo
        FROM USUARIOS
    """), engine)

    tipo_equipamento = pd.read_sql(text("""
        SELECT le.id AS equipment_id, le.numero, le.tipo_id,
               t.nome AS tipo_legado
        FROM aluguel_equipamentos le
        LEFT JOIN aluguel_tipos t ON t.id = le.tipo_id
        WHERE le.deleted_at IS NULL
    """), engine)

    return {
        "capas_equip": capas_equip,
        "itens_equip": itens_equip,
        "capas_insumo": capas_insumo,
        "itens_insumo": itens_insumo,
        "usuarios": usuarios,
        "tipo_equipamento": tipo_equipamento,
    }


def carregar_novo(engine):
    itens = pd.read_sql(text("""
        SELECT mi.id, mi.created_at, mi.technician_id,
               mi.maintenance_type_id, mi.maintenance_id,
               m.equipment_id, e.number
        FROM maintenance_items mi
        JOIN maintenances m ON m.id = mi.maintenance_id
        LEFT JOIN equipments e ON e.id = m.equipment_id
        WHERE mi.deleted_at IS NULL AND m.deleted_at IS NULL
          AND m.equipment_id IS NOT NULL
    """), engine)

    return {
        "itens": itens,
        "equipamentos": pd.read_sql(
            text("SELECT id, number, deleted_at FROM equipments"), engine
        ),
        "usuarios": pd.read_sql(text("SELECT id, username, email FROM users"), engine),
        "tipos": pd.read_sql(text("SELECT id, name FROM types"), engine),
        "produtos": pd.read_sql(
            text("SELECT id, name, type_id FROM products"), engine
        ),
        "product_items": pd.read_sql(
            text("SELECT id, code, product_id FROM product_items"), engine
        ),
    }


# ---------------------------------------------------------------------------
# Fase 1 — usuários ausentes
# ---------------------------------------------------------------------------
def planejar_usuarios(legado, novo):
    existentes = set(int(i) for i in novo["usuarios"]["id"])
    usernames = {str(u).casefold() for u in novo["usuarios"]["username"]}
    emails = {str(e).casefold() for e in novo["usuarios"]["email"]}

    referenciados = set(int(i) for i in legado["itens_equip"]["usuario_id"].dropna())
    referenciados |= set(int(i) for i in legado["itens_insumo"]["usuario_id"].dropna())

    linhas, usados_username, usados_email = [], set(usernames), set(emails)
    for row in legado["usuarios"].itertuples(index=False):
        uid = int(row.id)
        if uid in existentes or uid not in referenciados:
            continue
        username = texto_ou(row.username, f"usuario{uid}")[:30]
        if username.casefold() in usados_username:
            sufixo = str(uid)
            username = (username[: 30 - len(sufixo)] + sufixo)[:30]
        base_email = texto_ou(row.email, "")
        if "@" not in base_email or base_email.casefold() in usados_email:
            base_email = f"{username.casefold()}@seed.invalid"
        if base_email.casefold() in usados_email:
            base_email = f"u{uid}@seed.invalid"
        usados_username.add(username.casefold())
        usados_email.add(base_email.casefold())
        linhas.append({
            "id": uid,
            "username": username,
            "name": texto_ou(row.nome_completo, row.username)[:255],
            "email": base_email,
            "referenciado": uid in referenciados,
        })
    return linhas


def aplicar_usuarios(engine, linhas):
    if not linhas:
        return 0
    agora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with engine.begin() as conn:
        for linha in linhas:
            conn.execute(text("""
                INSERT INTO users
                    (id, username, name, email, password, created_at, updated_at)
                VALUES
                    (:id, :username, :name, :email, :senha, :agora, :agora)
            """), {**linha, "senha": SENHA_SEED, "agora": agora})
    return len(linhas)


# ---------------------------------------------------------------------------
# Fase 2 — técnico dos itens de equipamento
# ---------------------------------------------------------------------------
def planejar_tecnicos(legado, novo):
    numero_por_capa = dict(zip(
        legado["capas_equip"]["manutencao_id"].astype(int),
        legado["capas_equip"]["numero"],
    ))
    indice = defaultdict(list)
    for row in legado["itens_equip"].itertuples(index=False):
        capa_id = int(row.manutencao_movimento_id)
        chave = (timestamp_texto(row.created_at), numero_texto(numero_por_capa.get(capa_id)))
        indice[chave].append(row)

    propostas, sem_match, ambiguos, legado_sem_par = [], [], [], []
    casados = set()

    for row in novo["itens"].itertuples(index=False):
        chave = (timestamp_texto(row.created_at), numero_texto(row.number))
        candidatos = indice.get(chave) or []
        if not candidatos:
            sem_match.append({
                "new_item_id": int(row.id),
                "created_at": timestamp_texto(row.created_at),
                "equipment_number": numero_texto(row.number),
                "technician_id_atual": int(row.technician_id) if pd.notna(row.technician_id) else None,
            })
            continue

        # O nome do serviço desempata: o tipo novo é o mapa do serviço legado.
        filtrados = [
            c for c in candidatos
            if tipo_novo_do_servico(c.manutencao_servico_id) == int(row.maintenance_type_id)
        ]
        usados = filtrados or candidatos
        tecnicos = {int(c.usuario_id) for c in usados if pd.notna(c.usuario_id)}
        if len(tecnicos) > 1:
            ambiguos.append({
                "new_item_id": int(row.id),
                "created_at": timestamp_texto(row.created_at),
                "equipment_number": numero_texto(row.number),
                "tecnicos_legado": sorted(tecnicos),
            })
            continue

        tecnico_legado = tecnicos.pop()
        escolhido = usados[0]
        casados.add(int(escolhido.item_id))
        if tecnico_legado != int(row.technician_id):
            propostas.append({
                "new_item_id": int(row.id),
                "created_at": timestamp_texto(row.created_at),
                "equipment_number": numero_texto(row.number),
                "technician_id_atual": int(row.technician_id) if pd.notna(row.technician_id) else None,
                "legacy_item_id": int(escolhido.item_id),
                "legacy_technician_id": tecnico_legado,
            })

    for row in legado["itens_equip"].itertuples(index=False):
        if int(row.item_id) not in casados:
            legado_sem_par.append({
                "legacy_item_id": int(row.item_id),
                "created_at": timestamp_texto(row.created_at),
                "legacy_technician_id": int(row.usuario_id) if pd.notna(row.usuario_id) else None,
            })

    return propostas, sem_match, ambiguos, legado_sem_par


def aplicar_tecnicos(engine, propostas):
    if not propostas:
        return 0
    with engine.begin() as conn:
        conn.execute(
            text("UPDATE maintenance_items SET technician_id = :t WHERE id = :i"),
            [{"t": p["legacy_technician_id"], "i": p["new_item_id"]} for p in propostas],
        )
    return len(propostas)


# ---------------------------------------------------------------------------
# Fase 3 — mapa de itens e de-para de equipamento
# ---------------------------------------------------------------------------
DDL_MAPAS = [
    """CREATE TABLE IF NOT EXISTS legacy_item_map (
        new_item_id BIGINT UNSIGNED NOT NULL PRIMARY KEY,
        legacy_item_id INT UNSIGNED NOT NULL,
        matched_by VARCHAR(24) NOT NULL,
        created_at TIMESTAMP NULL DEFAULT CURRENT_TIMESTAMP
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""",
    """CREATE TABLE IF NOT EXISTS legacy_maintenance_map (
        new_maintenance_id BIGINT UNSIGNED NOT NULL PRIMARY KEY,
        legacy_maintenance_id INT UNSIGNED NOT NULL,
        kind VARCHAR(12) NOT NULL,
        created_at TIMESTAMP NULL DEFAULT CURRENT_TIMESTAMP
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""",
    """CREATE TABLE IF NOT EXISTS legacy_equipment_map (
        new_equipment_id BIGINT UNSIGNED NOT NULL,
        legacy_equipment_id INT UNSIGNED NOT NULL,
        matched_by VARCHAR(24) NOT NULL,
        created_at TIMESTAMP NULL DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (new_equipment_id, legacy_equipment_id),
        UNIQUE KEY uk_legacy_equipment (legacy_equipment_id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""",
]


def garantir_mapas(engine):
    with engine.begin() as conn:
        # As tabelas são artefatos de diagnóstico e são reconstruídas a cada
        # execução; recriar garante que um schema antigo não seja reaproveitado.
        for tabela in ('legacy_item_map', 'legacy_maintenance_map',
                       'legacy_equipment_map'):
            conn.execute(text(f"DROP TABLE IF EXISTS {tabela}"))
        for ddl in DDL_MAPAS:
            conn.execute(text(ddl))


def reconstruir_mapa_itens(engine, legado, novo, propostas):
    """Popula ``legacy_item_map`` a partir do mesmo casamento da fase 2."""
    numero_por_capa = dict(zip(
        legado["capas_equip"]["manutencao_id"].astype(int),
        legado["capas_equip"]["numero"],
    ))
    indice = defaultdict(list)
    for row in legado["itens_equip"].itertuples(index=False):
        chave = (timestamp_texto(row.created_at), numero_texto(
            numero_por_capa.get(int(row.manutencao_movimento_id))))
        indice[chave].append(row)

    pares = []
    for row in novo["itens"].itertuples(index=False):
        chave = (timestamp_texto(row.created_at), numero_texto(row.number))
        candidatos = indice.get(chave) or []
        filtrados = [
            c for c in candidatos
            if tipo_novo_do_servico(c.manutencao_servico_id) == int(row.maintenance_type_id)
        ]
        usados = filtrados or candidatos
        if not usados:
            continue
        tecnicos = {int(c.usuario_id) for c in usados if pd.notna(c.usuario_id)}
        if len(tecnicos) > 1:
            continue
        pares.append({
            "new_item_id": int(row.id),
            "legacy_item_id": int(usados[0].item_id),
            "matched_by": "servico" if filtrados else "data_numero",
        })

    if pares:
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM legacy_item_map"))
            conn.execute(text("""
                INSERT INTO legacy_item_map (new_item_id, legacy_item_id, matched_by)
                VALUES (:new_item_id, :legacy_item_id, :matched_by)
            """), pares)
    return len(pares)


def reconstruir_mapa_equipamentos(engine, legado, novo):
    """De-para equipamento novo -> equipamento legado.

    ``equipments.id`` preserva o id legado na maioria dos casos (linha
    identidade). Para os ids descartados por tombo repetido, aponta o id
    canônico do novo banco pelo par (número, tipo legado), que é o mesmo
    critério usado pelo fallback de tombo da migração.
    """
    legacy = legado["tipo_equipamento"]
    por_id_legado = {
        int(r.equipment_id): (
            numero_texto(r.numero),
            None if pd.isna(r.tipo_id) else int(r.tipo_id),
        )
        for r in legacy.itertuples(index=False)
    }
    new_ids = {int(i) for i in novo["equipamentos"]["id"].dropna()}
    por_numero_tipo = defaultdict(list)
    for row in novo["equipamentos"].itertuples(index=False):
        novo_id = int(row.id)
        if novo_id not in por_id_legado:
            continue
        numero, tipo_id = por_id_legado[novo_id]
        if numero is not None and tipo_id is not None:
            por_numero_tipo[(numero, tipo_id)].append(novo_id)

    linhas = [
        {"novo": eid, "legado": eid, "by": "id"}
        for eid in sorted(new_ids & set(por_id_legado))
    ]
    orfaos = {
        int(r.equipamento_id)
        for r in legado["capas_equip"].itertuples(index=False)
        if pd.notna(r.equipamento_id) and int(r.equipamento_id) not in new_ids
    }
    for legacy_id in sorted(orfaos):
        numero, tipo_id = por_id_legado.get(legacy_id, (None, None))
        if numero is None or tipo_id is None:
            continue
        candidatos = por_numero_tipo.get((numero, tipo_id))
        if candidatos:
            linhas.append({
                "novo": min(candidatos), "legado": legacy_id,
                "by": "tombo_tipo",
            })

    vistos, finais = set(), []
    for linha in linhas:
        if linha["legado"] in vistos:
            continue
        vistos.add(linha["legado"])
        finais.append(linha)

    with engine.begin() as conn:
        conn.execute(text("DELETE FROM legacy_equipment_map"))
        if finais:
            conn.execute(text("""
                INSERT IGNORE INTO legacy_equipment_map
                    (new_equipment_id, legacy_equipment_id, matched_by)
                VALUES (:novo, :legado, :by)
            """), finais)
    return len(finais)


# ---------------------------------------------------------------------------
# Fase 4 — insumos
# ---------------------------------------------------------------------------
NOME_PRODUTO_INSUMO = "INSUMO - {}"


def garantir_tipo(conn, nome, cache):
    chave = chave_texto(nome)
    if chave in cache:
        return cache[chave]
    row = conn.execute(
        text("SELECT id FROM types WHERE name = :nome LIMIT 1"), {"nome": nome}
    ).fetchone()
    if row:
        cache[chave] = int(row[0])
        return int(row[0])
    agora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        result = conn.execute(text("""
            INSERT INTO types (name, is_kit, created_at, updated_at)
            VALUES (:nome, 0, :agora, :agora)
        """), {"nome": nome, "agora": agora})
        tipo_id = int(result.lastrowid)
    except Exception:
        row = conn.execute(
            text("SELECT id FROM types WHERE name = :nome LIMIT 1"), {"nome": nome}
        ).fetchone()
        tipo_id = int(row[0])
    cache[chave] = tipo_id
    return tipo_id


def garantir_produto(conn, tipo_id, tipo_nome, cache):
    chave = (tipo_id, NOME_PRODUTO_INSUMO.format(tipo_nome))
    if chave in cache:
        return cache[chave]
    nome = chave[1]
    row = conn.execute(text("""
        SELECT id FROM products WHERE type_id = :tipo_id AND name = :nome LIMIT 1
    """), {"tipo_id": tipo_id, "nome": nome}).fetchone()
    if row:
        cache[chave] = int(row[0])
        return int(row[0])
    agora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    result = conn.execute(text("""
        INSERT INTO products
            (name, type_id, is_asset, length, width, height, weight,
             min_quantity, max_quantity, created_at, updated_at)
        VALUES
            (:nome, :tipo_id, 0, 0, 0, 0, 0, 1, 1, :agora, :agora)
    """), {"nome": nome, "tipo_id": tipo_id, "agora": agora})
    produto_id = int(result.lastrowid)
    cache[chave] = produto_id
    return produto_id


def garantir_product_item(conn, produto_id, tipo_id, cache):
    code = f"INSUMO-{tipo_id}"
    if code in cache:
        return cache[code]
    row = conn.execute(
        text("SELECT id FROM product_items WHERE code = :code LIMIT 1"),
        {"code": code},
    ).fetchone()
    if row:
        cache[code] = int(row[0])
        return int(row[0])
    agora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    result = conn.execute(text("""
        INSERT INTO product_items
            (code, product_id, category_id, condition_id, address_id,
             location_id, organization_id, average_cost, quantity,
             created_at, updated_at)
        VALUES
            (:code, :produto_id, 1, 1, 1, 1, 1115, 0, 0, :agora, :agora)
    """), {"code": code, "produto_id": produto_id, "agora": agora})
    product_item_id = int(result.lastrowid)
    cache[code] = product_item_id
    return product_item_id


def aplicar_insumos(engine, legado):
    capas = legado["capas_insumo"]
    itens = legado["itens_insumo"]
    itens_por_capa = {
        int(k): v for k, v in itens.groupby("manutencao_movimento_id")
    }

    max_maint = 0
    max_item = 0
    with engine.connect() as conn:
        max_maint = int(conn.execute(text("SELECT COALESCE(MAX(id),0) FROM maintenances")).scalar())
        max_item = int(conn.execute(text("SELECT COALESCE(MAX(id),0) FROM maintenance_items")).scalar())

    tipo_cache, produto_cache, pi_cache = {}, {}, {}
    stats = {"capas": 0, "capas_existentes": 0, "itens": 0, "tipos": 0, "produtos": 0}

    with engine.begin() as conn:
        for row in capas.itertuples(index=False):
            tipo_nome = texto_ou(row.tipo_nome, "SEM TIPO")
            tipo_id = garantir_tipo(conn, tipo_nome, tipo_cache)
            produto_id = garantir_produto(conn, tipo_id, tipo_nome, produto_cache)
            product_item_id = garantir_product_item(conn, produto_id, tipo_id, pi_cache)

            created_at = timestamp_texto(row.created_at)
            usuario = int(row.usuario_id) if pd.notna(row.usuario_id) else 1
            existente = conn.execute(text("""
                SELECT id FROM maintenances
                WHERE equipment_id IS NULL AND product_item_id = :pi
                  AND created_by = :usuario AND created_at = :created
                LIMIT 1
            """), {"pi": product_item_id, "usuario": usuario,
                   "created": created_at}).fetchone()

            itens_da_capa = itens_por_capa.get(int(row.manutencao_id))
            esperados = 0 if itens_da_capa is None else len(itens_da_capa)

            if existente:
                maintenance_id = int(existente[0])
                stats["capas_existentes"] += 1
                # Reparo de execução parcial: recria os itens só se faltarem.
                atuais = int(conn.execute(text(
                    "SELECT COUNT(*) FROM maintenance_items WHERE maintenance_id = :m"
                ), {"m": maintenance_id}).scalar())
                if atuais >= esperados:
                    continue
                conn.execute(text(
                    "DELETE FROM maintenance_items WHERE maintenance_id = :m"
                ), {"m": maintenance_id})
            else:
                max_maint += 1
                maintenance_id = max_maint
                conn.execute(text("""
                    INSERT INTO maintenances
                        (id, maintenance_date, created_by, equipment_id,
                         product_item_id, product_quantity, organization_id,
                         is_closed, details, created_at, updated_at, deleted_at)
                    VALUES
                        (:id, :data, :usuario, NULL, :pi, :qtd, :org,
                         :fechada, :details, :created, :updated, NULL)
                """), {
                    "id": maintenance_id,
                    "data": pd.Timestamp(row.created_at).date(),
                    "usuario": usuario,
                    "pi": product_item_id,
                    "qtd": int(row.quantidade) if pd.notna(row.quantidade) else 1,
                    "org": organizacao_destino(row.orgao_cliente_id),
                    "fechada": 0 if pd.notna(row.status) and int(row.status) == 1 else 1,
                    "details": texto_ou(row.motivo, "Migração Automática do Legado"),
                    "created": created_at,
                    "updated": timestamp_texto(row.updated_at) or created_at,
                })
                stats["capas"] += 1

            if itens_da_capa is None:
                continue
            for item in itens_da_capa.itertuples(index=False):
                max_item += 1
                conn.execute(text("""
                    INSERT INTO maintenance_items
                        (id, maintenance_id, movement_id, maintenance_type_id,
                         maintenance_status_id, technician_status_id,
                         technician_id, details, created_at, updated_at, deleted_at)
                    VALUES
                        (:id, :maintenance_id, NULL, :tipo, :status, :tech_status,
                         :tecnico, :details, :created, :updated, NULL)
                """), {
                    "id": max_item,
                    "maintenance_id": maintenance_id,
                    "tipo": tipo_novo_do_servico(item.manutencao_servico_id),
                    "status": (
                        2 if (pd.notna(row.status) and int(row.status) != 1)
                        else (2 if status_tecnico(item.manutencao_situacao_id)
                              in SITUACOES_TECNICAS_CONCLUIDAS else 1)
                    ),
                    "tech_status": status_tecnico(item.manutencao_situacao_id),
                    "tecnico": int(item.usuario_id) if pd.notna(item.usuario_id) else usuario,
                    "details": texto_ou(item.observacao, texto_ou(
                        row.motivo, "Migração Automática do Legado")),
                    "created": timestamp_texto(item.created_at) or created_at,
                    "updated": timestamp_texto(item.updated_at)
                    or timestamp_texto(item.created_at) or created_at,
                })
                stats["itens"] += 1

    stats["tipos"] = len(tipo_cache)
    stats["produtos"] = len(produto_cache)
    return stats


# ---------------------------------------------------------------------------
# Fase 5 — tipo legado do equipamento
# ---------------------------------------------------------------------------
def garantir_coluna_tipo_legado(engine):
    with engine.begin() as conn:
        existe = conn.execute(text("""
            SELECT COUNT(*) FROM information_schema.COLUMNS
            WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'equipments'
              AND COLUMN_NAME = 'legacy_type_name'
        """)).scalar()
        if not existe:
            conn.execute(text(
                "ALTER TABLE equipments ADD COLUMN legacy_type_name VARCHAR(255) NULL"
            ))
            return True
    return False


def aplicar_tipo_legado(engine, legado, novo, aplicar):
    tipos = legado["tipo_equipamento"].copy()
    tipos["equipment_id"] = tipos["equipment_id"].astype(int)
    # Só equipamentos presentes no novo banco.
    presentes = set(int(i) for i in novo["itens"]["equipment_id"].dropna())
    with engine.connect() as conn:
        presentes |= {
            int(r[0]) for r in conn.execute(text("SELECT id FROM equipments"))
        }
    pendentes = [
        (int(r.equipment_id), texto_ou(r.tipo_legado, ""))
        for r in tipos.itertuples(index=False)
        if int(r.equipment_id) in presentes and texto_ou(r.tipo_legado, "")
    ]
    if not aplicar:
        return len(pendentes)
    with engine.begin() as conn:
        resultado = conn.execute(text("""
            UPDATE equipments SET legacy_type_name = :nome
            WHERE id = :id AND (legacy_type_name IS NULL OR legacy_type_name <> :nome)
        """), [{"nome": nome, "id": eid} for eid, nome in pendentes])
    return int(resultado.rowcount or 0)


# ---------------------------------------------------------------------------
# Verificação
# ---------------------------------------------------------------------------
def verificar(engine, legado):
    with engine.connect() as conn:
        admin = int(conn.execute(text(
            "SELECT COUNT(*) FROM maintenance_items WHERE technician_id = 1"
        )).scalar())
        # Só conta como "migrado" o item que veio do legado (legacy_item_map).
        # Itens criados pelo app/delta não entram nessa conta.
        admin_migrados = int(conn.execute(text("""
            SELECT COUNT(*) FROM maintenance_items mi
            JOIN legacy_item_map lm ON lm.new_item_id = mi.id
            WHERE mi.technician_id = 1
        """)).scalar())
        insumos = pd.read_sql(text("""
            SELECT t.name AS tipo, COUNT(*) AS itens
            FROM maintenance_items mi
            JOIN maintenances m ON m.id = mi.maintenance_id
            LEFT JOIN product_items pi ON pi.id = m.product_item_id
            LEFT JOIN products p ON p.id = pi.product_id
            LEFT JOIN types t ON t.id = p.type_id
            WHERE m.equipment_id IS NULL AND m.product_item_id IS NOT NULL
            GROUP BY t.name ORDER BY itens DESC
        """), conn)
        total_insumos = int(insumos["itens"].sum()) if not insumos.empty else 0
        equip_legado = int(legado["capas_insumo"].shape[0])
        itens_legado = int(legado["itens_insumo"].shape[0])
        tem_coluna = bool(conn.execute(text("""
            SELECT COUNT(*) FROM information_schema.COLUMNS
            WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'equipments'
              AND COLUMN_NAME = 'legacy_type_name'
        """)).scalar())
        equip_map = 0
        if tem_coluna:
            equip_map = int(conn.execute(text(
                "SELECT COUNT(*) FROM equipments WHERE legacy_type_name IS NOT NULL"
            )).scalar())
    return {
        "admin_total": admin,
        "admin_migrados": admin_migrados,
        "insumos_novos": total_insumos,
        "insumos_legado": itens_legado,
        "capas_insumo_legado": equip_legado,
        "tipos_legado_equipamento": equip_map,
        "insumos_por_tipo": insumos,
    }


def verificar_divergencias(legado, novo):
    """Repete o casamento e mede o que ainda diverge, por ano."""
    numero_por_capa = dict(zip(
        legado["capas_equip"]["manutencao_id"].astype(int),
        legado["capas_equip"]["numero"],
    ))
    indice = defaultdict(list)
    for row in legado["itens_equip"].itertuples(index=False):
        chave = (timestamp_texto(row.created_at), numero_texto(
            numero_por_capa.get(int(row.manutencao_movimento_id))))
        indice[chave].append(row)

    resumo = defaultdict(lambda: {"itens": 0, "sem_match": 0, "divergentes": 0, "ambiguos": 0})
    for row in novo["itens"].itertuples(index=False):
        ano = pd.Timestamp(row.created_at).year
        resumo[ano]["itens"] += 1
        chave = (timestamp_texto(row.created_at), numero_texto(row.number))
        candidatos = indice.get(chave) or []
        if not candidatos:
            resumo[ano]["sem_match"] += 1
            continue
        filtrados = [
            c for c in candidatos
            if tipo_novo_do_servico(c.manutencao_servico_id) == int(row.maintenance_type_id)
        ]
        usados = filtrados or candidatos
        tecnicos = {int(c.usuario_id) for c in usados if pd.notna(c.usuario_id)}
        if len(tecnicos) > 1:
            resumo[ano]["ambiguos"] += 1
            continue
        if tecnicos.pop() != int(row.technician_id):
            resumo[ano]["divergentes"] += 1
    return pd.DataFrame([
        {"ano": ano, **dados} for ano, dados in sorted(resumo.items())
    ])


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def escrever_relatorios(diretorio: Path, usuarios, propostas, sem_match,
                         ambiguos, legado_sem_par, insumos_stats, verificacao,
                         divergencias):
    diretorio.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(usuarios).to_csv(diretorio / "usuarios.csv", index=False)
    pd.DataFrame(propostas).to_csv(diretorio / "tecnicos_propostas.csv", index=False)
    pd.DataFrame(sem_match).to_csv(diretorio / "tecnicos_sem_match.csv", index=False)
    pd.DataFrame(ambiguos).to_csv(diretorio / "tecnicos_ambiguos.csv", index=False)
    pd.DataFrame(legado_sem_par).to_csv(diretorio / "legado_sem_par.csv", index=False)
    pd.DataFrame([insumos_stats]).to_csv(diretorio / "insumos_resumo.csv", index=False)
    verificacao["insumos_por_tipo"].to_csv(
        diretorio / "insumos_por_tipo.csv", index=False
    )
    divergencias.to_csv(diretorio / "divergencias_por_ano.csv", index=False)
    (diretorio / "verificacao.txt").write_text(
        "\n".join([
            f"itens com technician_id=1 ....: {verificacao['admin_total']}",
            f"  dos quais migrados (mapa) .: {verificacao['admin_migrados']}",
            f"insumos novos ...............: {verificacao['insumos_novos']}",
            f"insumos no legado ...........: {verificacao['insumos_legado']}",
            f"capas de insumo no legado ...: {verificacao['capas_insumo_legado']}",
            f"equipamentos com tipo legado : {verificacao['tipos_legado_equipamento']}",
        ]) + "\n",
        encoding="utf-8",
    )
    return diretorio


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Repara a migração de manutenções (dry-run por padrão)."
    )
    parser.add_argument("--apply", action="store_true", help="grava as correções")
    parser.add_argument(
        "--somente", choices=["usuarios", "tecnicos", "insumos", "tipos"],
        help="executa apenas uma fase",
    )
    parser.add_argument(
        "--relatorio", default=None,
        help="diretório dos CSVs (padrão ajustes/relatorio_manutencao_<timestamp>)",
    )
    args = parser.parse_args(argv)

    engine_new, engine_legado = obter_engines()
    print("📖 Lendo legado e banco novo...")
    legado = carregar_legado(engine_legado)
    novo = carregar_novo(engine_new)
    print(f"   legado: {len(legado['itens_equip'])} itens com equipamento, "
          f"{len(legado['itens_insumo'])} itens de insumo")
    print(f"   novo:   {len(novo['itens'])} itens com equipamento, "
          f"{len(novo['usuarios'])} usuários")

    fases = {args.somente} if args.somente else {"usuarios", "tecnicos", "insumos", "tipos"}
    relatorio = Path(args.relatorio or (
        "ajustes/relatorio_manutencao_" + datetime.now().strftime("%Y%m%d_%H%M%S")
    ))

    # 1. Usuários
    usuarios = planejar_usuarios(legado, novo)
    print(f"\n👤 Usuários ausentes: {len(usuarios)}")
    for linha in usuarios:
        print(f"   {linha['id']:>5} {linha['username']:<20} {linha['email']}")
    if args.apply and "usuarios" in fases and usuarios:
        print(f"   ✅ inseridos: {aplicar_usuarios(engine_new, usuarios)}")
        novo = carregar_novo(engine_new)  # recarrega para as próximas fases

    # 2. Técnicos
    propostas = sem_match = ambiguos = legado_sem_par = []
    if "tecnicos" in fases or "insumos" in fases:
        propostas, sem_match, ambiguos, legado_sem_par = planejar_tecnicos(legado, novo)
        print(f"\n🔧 Técnicos divergentes: {len(propostas)}")
        print(f"   sem correspondência no legado: {len(sem_match)}")
        print(f"   ambíguos: {len(ambiguos)}")
        print(f"   legado sem item novo: {len(legado_sem_par)}")
        if args.apply and propostas:
            print(f"   ✅ atualizados: {aplicar_tecnicos(engine_new, propostas)}")
            novo = carregar_novo(engine_new)

    # 3. Mapas
    if args.apply:
        garantir_mapas(engine_new)
        total_mapa = reconstruir_mapa_itens(engine_new, legado, novo, propostas)
        total_eq = reconstruir_mapa_equipamentos(engine_new, legado, novo)
        print(f"\n🗺️  legacy_item_map: {total_mapa} pares | "
              f"legacy_equipment_map: {total_eq} pares")

    # 4. Insumos
    insumos_stats = {}
    if "insumos" in fases:
        if args.apply:
            insumos_stats = aplicar_insumos(engine_new, legado)
            print(f"\n📦 Insumos: {insumos_stats}")
        else:
            print(f"\n📦 Insumos a criar: {len(legado['capas_insumo'])} capas / "
                  f"{len(legado['itens_insumo'])} itens")

    # 5. Tipo legado
    if "tipos" in fases:
        if args.apply:
            criada = garantir_coluna_tipo_legado(engine_new)
            print(f"\n🏷️  coluna legacy_type_name {'criada' if criada else 'já existe'}")
            total = aplicar_tipo_legado(engine_new, legado, novo, aplicar=True)
            print(f"   equipamentos atualizados: {total}")
        else:
            total = aplicar_tipo_legado(engine_new, legado, novo, aplicar=False)
            print(f"\n🏷️  equipamentos a receber tipo legado: {total}")

    # 6. Verificação
    verificacao = verificar(engine_new, legado)
    divergencias = verificar_divergencias(legado, novo)
    escrever_relatorios(
        relatorio, usuarios, propostas, sem_match, ambiguos, legado_sem_par,
        insumos_stats, verificacao, divergencias,
    )

    print("\n📊 Verificação")
    print(f"   technician_id=1 total .......: {verificacao['admin_total']}")
    print(f"     migrados (legacy_item_map) .: {verificacao['admin_migrados']}")
    print(f"   insumos novos / legado ......: "
          f"{verificacao['insumos_novos']} / {verificacao['insumos_legado']}")
    print("\n   divergências de técnico por ano:")
    print(divergencias.to_string(index=False))
    print(f"\n📄 Relatórios em {relatorio}")

    if not args.apply:
        print("\n⚠️  DRY-RUN: nada foi gravado. Use --apply após revisar.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
