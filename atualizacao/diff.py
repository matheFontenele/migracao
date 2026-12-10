"""Comparação entre o dump legado e o banco novo migrado.

Somente leitura. Gera relatórios em ``ajustes/atualizacao_diaria_<TS>/``.
A aplicação das diferenças é feita em módulo separado (fase seguinte).
"""
from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path

import pandas as pd
from sqlalchemy import text

from comparar_status_equipamentos import MAPA_STATUS, limpar_tombo
from config.config import CLIENTES_ESTOQUE
from movimentos.migracao_movimentos import descobrir_id_organizacao_destino

TIPOS_MOVIMENTO = {
    1: "Aluguel",
    2: "Devolução",
    3: "Substituição (devolução)",
    5: "Substituição (aluguel)",
    7: "Reserva",
}


def _watermark(estado, fonte):
    info = estado.get(fonte) or {}
    return int(info.get("ultimo_id") or 0), info.get("ultimo_updated_at")


def _mapa_clientes(conn):
    rows = conn.execute(text("""
        SELECT legacy_customer_id, MIN(addressable_id) AS customer_id
        FROM addresses
        WHERE legacy_customer_id IS NOT NULL
        GROUP BY legacy_customer_id
    """)).all()
    return {int(leg): int(cid) for leg, cid in rows}


def _mapa_equipamentos(conn):
    rows = conn.execute(text("""
        SELECT legacy_equipment_id, new_equipment_id FROM legacy_equipment_map
    """)).all()
    return {int(leg): int(novo) for leg, novo in rows}


# Só estes tipos de vínculo guardam id de `aluguel_movimento`. Os tipos
# ``substituicao``/``substituicao_envio`` guardam o id de
# ``aluguel_substituicao`` e colidiriam com movimentos antigos de mesmo número.
KINDS_MOVIMENTO = {
    "aluguel", "aluguel_historico", "substituicao_dev",
    "substituicao_env", "devolucao", "reserva",
}


def _mapa_movimentos(conn):
    rows = conn.execute(text("""
        SELECT legacy_kind, legacy_id, new_movement_id FROM legacy_movement_map
    """)).mappings().all()
    por_legacy: dict[int, set[int]] = {}
    for r in rows:
        if r["legacy_kind"] not in KINDS_MOVIMENTO:
            continue
        por_legacy.setdefault(int(r["legacy_id"]), set()).add(
            int(r["new_movement_id"]))
    return por_legacy


def _dia_do_dump(engine_legado) -> date:
    """Dia do dump (último timestamp gravado nas tabelas que alimentam a diária)."""
    with engine_legado.connect() as c:
        valor = c.execute(text("""
            SELECT MAX(d) FROM (
                SELECT MAX(updated_at) AS d FROM aluguel_movimento
                UNION ALL SELECT MAX(updated_at) FROM aluguel_equipamentos
                UNION ALL SELECT MAX(updated_at) FROM aluguel_clientes
                UNION ALL SELECT MAX(updated_at) FROM aluguel_manutencao_movimento
                UNION ALL SELECT MAX(created_at) FROM aluguel_movimento_itens
            ) x
        """)).scalar()
    return valor.date() if valor else date.today()


def _clientes(engine_new, engine_legado, estado, dia):
    ultimo_id, ultimo_upd = _watermark(estado, "aluguel_clientes")
    with engine_legado.connect() as c:
        legado = pd.read_sql(text("""
            SELECT id, nome_razao_social, cpf_cnpj, cgc, telefone, celular,
                   cidade, estado, orgao_id, created_at, updated_at, deleted_at
            FROM aluguel_clientes
        """), c)
    with engine_new.connect() as c:
        mapa = _mapa_clientes(c)
        clientes = pd.read_sql(text(
            "SELECT id, name, deleted_at, updated_at FROM customers"), c)
    clientes = clientes.set_index("id")
    legado["customer_id"] = legado["id"].map(mapa)

    novos = legado[(legado["id"] > ultimo_id) & legado["deleted_at"].isna()
                   & legado["customer_id"].isna()]
    alterados = legado[(legado["id"] <= ultimo_id)
                       & (legado["updated_at"] >= pd.Timestamp(dia))
                       & legado["customer_id"].notna()]
    excluidos = legado[(legado["deleted_at"] >= pd.Timestamp(dia))
                       & legado["customer_id"].notna()]
    excluidos = excluidos[[
        cid in clientes.index and pd.isna(clientes.loc[cid, "deleted_at"])
        for cid in excluidos["customer_id"]
    ]] if len(excluidos) else excluidos
    return {"novos": novos, "alterados": alterados, "excluidos": excluidos}


def _equipamentos(engine_new, engine_legado, estado, dia):
    ultimo_id, ultimo_upd = _watermark(estado, "aluguel_equipamentos")
    with engine_legado.connect() as c:
        legado = pd.read_sql(text("""
            SELECT id, numero, nome, situacao_id, orgao_id, data_locacao,
                   created_at, updated_at, deleted_at
            FROM aluguel_equipamentos
        """), c)
        situacoes = dict(pd.read_sql(
            text("SELECT id, nome FROM aluguel_situacao"), c).values)
        mov_legado = pd.read_sql(text("""
            SELECT mi.equipamento_id, m.cliente_id, m.data, m.id
            FROM aluguel_movimento m
            JOIN aluguel_movimento_itens mi ON mi.movimento_id = m.id
            WHERE m.tipo_id IN (1, 2, 5)
              AND m.deleted_at IS NULL AND mi.deleted_at IS NULL
        """), c)
    with engine_new.connect() as c:
        mapa = _mapa_equipamentos(c)
        novo = pd.read_sql(text("""
            SELECT id, number, name, status_id, current_organization_id,
                   updated_at, deleted_at
            FROM equipments
        """), c)
        ultimo_mov = pd.read_sql(text("""
            SELECT mi.equipment_id, MAX(m.movement_date) AS ultimo_movimento
            FROM movement_items mi JOIN movements m ON m.id = mi.movement_id
            WHERE m.deleted_at IS NULL
            GROUP BY mi.equipment_id
        """), c)
        status_nomes = dict(pd.read_sql(
            text("SELECT id, name FROM status"), c).values)
    novo = novo.set_index("id")
    ultimo_mov = ultimo_mov.set_index("equipment_id")["ultimo_movimento"]
    mov_legado = mov_legado.sort_values(
        ["equipamento_id", "data", "id"]).drop_duplicates(
        "equipamento_id", keep="last")
    ultimo_cliente_legado = dict(zip(
        mov_legado["equipamento_id"].astype(int), mov_legado["cliente_id"]))
    legado["equipment_id"] = legado["id"].map(mapa).fillna(legado["id"]).astype(int)

    def linha_status(row):
        novo_id = int(row["equipment_id"])
        atual = novo.loc[novo_id] if novo_id in novo.index else None
        esperado = MAPA_STATUS.get(int(row["situacao_id"])) \
            if pd.notna(row["situacao_id"]) else None
        if atual is None:
            classe = "SEM_MATCH_REFATORADO"
        elif esperado is None:
            classe = "SITUACAO_NAO_MAPEADA"
        elif int(atual["status_id"] or 0) == esperado:
            classe = "OK"
        else:
            classe = "DIVERGENTE"
        mov_local = ultimo_mov.get(novo_id)
        referencia = row["data_locacao"] if pd.notna(row["data_locacao"]) \
            else row["updated_at"]
        protegido = bool(pd.notna(mov_local) and pd.notna(referencia)
                         and mov_local > referencia)
        cliente_legado = ultimo_cliente_legado.get(int(row["id"]))
        return pd.Series({
            "equipment_id": novo_id,
            "tombo": limpar_tombo(row["numero"]),
            "situacao_legado_id": row["situacao_id"],
            "situacao_legado_nome": situacoes.get(row["situacao_id"], ""),
            "status_atual_id": atual["status_id"] if atual is not None else "",
            "status_atual_nome": status_nomes.get(
                int(atual["status_id"]), "") if atual is not None
            and pd.notna(atual["status_id"]) else "",
            "status_esperado_id": esperado if esperado is not None else "",
            "status_esperado_nome": status_nomes.get(esperado, "")
            if esperado is not None else "",
            "classificacao": classe,
            "movimento_local_posterior": protegido,
            "status_recente": bool(pd.notna(row["updated_at"])
                                   and row["updated_at"] >= pd.Timestamp(dia)),
            "cliente_estoque": bool(pd.notna(cliente_legado)
                                    and int(cliente_legado) in CLIENTES_ESTOQUE),
        })

    status = legado.apply(linha_status, axis=1) if len(legado) else pd.DataFrame()
    novos = legado[(legado["id"] > ultimo_id) & legado["deleted_at"].isna()
                   & ~legado["equipment_id"].isin(novo.index)]
    alterados = legado[(legado["id"] <= ultimo_id)
                       & (legado["updated_at"] >= pd.Timestamp(dia))
                       & legado["equipment_id"].isin(novo.index)]

    def campos_equipamento(row):
        atual = novo.loc[int(row["equipment_id"])]
        campos = set()
        org = descobrir_id_organizacao_destino(row["orgao_id"])
        if int(atual["current_organization_id"] or 0) != int(org):
            campos.add("organizacao")
        return ",".join(sorted(campos))

    if len(alterados):
        alterados = alterados.copy()
        alterados["campos_alterados"] = alterados.apply(
            campos_equipamento, axis=1)
        alterados = alterados[alterados["campos_alterados"] != ""]
    excluidos = legado[(legado["deleted_at"] >= pd.Timestamp(dia))
                       & legado["equipment_id"].isin(novo.index)]
    excluidos = excluidos[[
        pd.isna(novo.loc[eid, "deleted_at"]) for eid in excluidos["equipment_id"]
    ]] if len(excluidos) else excluidos
    return {
        "novos": novos,
        "alterados": alterados,
        "excluidos": excluidos,
        "status": status,
        "divergentes": status[status["classificacao"] == "DIVERGENTE"]
        if len(status) else status,
    }


def _manutencoes(engine_new, engine_legado, estado, dia):
    ultimo_id, ultimo_upd = _watermark(estado, "aluguel_manutencao_movimento")
    with engine_legado.connect() as c:
        legado = pd.read_sql(text("""
            SELECT id, manutencao_situacao_id, equipamento_id, cliente_id,
                   tipo_id, quantidade, motivo, status, created_at, updated_at,
                   deleted_at
            FROM aluguel_manutencao_movimento
        """), c)
    with engine_new.connect() as c:
        mapa = pd.read_sql(text("""
            SELECT legacy_maintenance_id, new_maintenance_id
            FROM legacy_maintenance_map
        """), c)
        novo = pd.read_sql(text("""
            SELECT id, equipment_id, is_closed, deleted_at, updated_at
            FROM maintenances
        """), c)
        mapa_equip = _mapa_equipamentos(c)
    mapa = dict(mapa.values)
    novo = novo.set_index("id")
    legado["maintenance_id"] = legado["id"].map(mapa)
    novos = legado[(legado["id"] > ultimo_id) & legado["deleted_at"].isna()
                   & legado["maintenance_id"].isna()]
    alterados = legado[(legado["id"] <= ultimo_id)
                       & (legado["updated_at"] >= pd.Timestamp(dia))
                       & legado["maintenance_id"].notna()]

    def campos_manutencao(row):
        atual = novo.loc[int(row["maintenance_id"])]
        campos = set()
        fechado = 0 if pd.notna(row["status"]) and int(row["status"]) == 1 else 1
        if int(atual["is_closed"]) != fechado:
            campos.add("fechamento")
        if pd.notna(row["equipamento_id"]):
            eq = mapa_equip.get(int(row["equipamento_id"]),
                                int(row["equipamento_id"]))
            if atual["equipment_id"] is None or int(atual["equipment_id"]) != eq:
                campos.add("equipamento")
        return ",".join(sorted(campos))

    if len(alterados):
        alterados = alterados.copy()
        alterados["campos_alterados"] = alterados.apply(
            campos_manutencao, axis=1)
        alterados = alterados[alterados["campos_alterados"] != ""]
    excluidos = legado[(legado["deleted_at"] >= pd.Timestamp(dia))
                       & legado["maintenance_id"].notna()]
    excluidos = excluidos[[
        mid in novo.index and pd.isna(novo.loc[mid, "deleted_at"])
        for mid in excluidos["maintenance_id"]
    ]] if len(excluidos) else excluidos
    return {"novos": novos, "alterados": alterados, "excluidos": excluidos}


def _movimentos(engine_new, engine_legado, estado, dia):
    ultimo_id, ultimo_upd = _watermark(estado, "aluguel_movimento")
    with engine_legado.connect() as c:
        legado = pd.read_sql(text("""
            SELECT id, tipo_id, cliente_id, orgao_id, data, usuario_id,
                   created_at, updated_at, deleted_at
            FROM aluguel_movimento
            WHERE tipo_id IN (1, 2, 3, 5, 7)
        """), c)
        itens = pd.read_sql(text("""
            SELECT id, movimento_id, equipamento_id
            FROM aluguel_movimento_itens
            WHERE deleted_at IS NULL
        """), c)
        substituicoes = pd.read_sql(text("""
            SELECT id, substituicao_aluguel_id, substituicao_devolucao_id
            FROM aluguel_substituicao
        """), c)
    with engine_new.connect() as c:
        mapa = _mapa_movimentos(c)
        mapa_clientes = _mapa_clientes(c)
        novo_mov = pd.read_sql(text("""
            SELECT id, recipient_customer_id, organization_id, movement_date
            FROM movements
        """), c).set_index("id")
    legado["tipo_nome"] = legado["tipo_id"].map(TIPOS_MOVIMENTO)
    equip_por_mov = itens.groupby("movimento_id")["equipamento_id"].apply(
        lambda s: ",".join(str(int(x)) for x in s if pd.notna(x)))

    def mapeado(mov_id):
        return mov_id in mapa

    novos = legado[(legado["id"] > ultimo_id) & legado["deleted_at"].isna()
                   & ~legado["id"].apply(mapeado)]
    alterados = legado[(legado["id"] <= ultimo_id)
                       & (legado["updated_at"] >= pd.Timestamp(dia))
                       & legado["deleted_at"].isna()
                       & legado["id"].apply(mapeado)]
    excluidos = legado[(legado["deleted_at"] >= pd.Timestamp(dia))
                       & (legado["id"] <= ultimo_id)
                       & legado["id"].apply(mapeado)]
    for df in (novos, alterados, excluidos):
        df["equipamentos"] = df["id"].map(equip_por_mov)

    def campos_alterados(row):
        """Compara os campos que importam; `updated_at` em massa não é mudança."""
        campos = set()
        for nid in mapa.get(int(row["id"]), ()):
            if nid not in novo_mov.index:
                continue
            novo = novo_mov.loc[nid]
            if pd.notna(row["cliente_id"]) and int(row["cliente_id"]) in mapa_clientes:
                if int(novo["recipient_customer_id"] or 0) != \
                        mapa_clientes[int(row["cliente_id"])]:
                    campos.add("cliente")
            tipo = int(row["tipo_id"])
            # Substituição: a organização do movimento é a do cliente/entrega,
            # não a do cabeçalho legado. Não é mudança a corrigir.
            if tipo not in (3, 5):
                org = descobrir_id_organizacao_destino(row["orgao_id"])
                if int(novo["organization_id"] or 0) != int(org):
                    campos.add("organizacao")
            if pd.notna(row["data"]):
                # Devolução/reserva usam created_at/updated_at no destino; o
                # que importa é o dia, não o minuto da gravação.
                if tipo in (2, 3, 7):
                    if pd.Timestamp(row["data"]).date() != \
                            pd.Timestamp(novo["movement_date"]).date():
                        campos.add("data")
                elif pd.Timestamp(row["data"]) != \
                        pd.Timestamp(novo["movement_date"]):
                    campos.add("data")
        return ",".join(sorted(campos))

    if len(alterados):
        alterados = alterados.copy()
        alterados["campos_alterados"] = alterados.apply(campos_alterados, axis=1)
        alterados = alterados[alterados["campos_alterados"] != ""]

    novas_substituicoes = substituicoes[substituicoes["id"] > ultimo_id]
    return {
        "novos": novos,
        "alterados": alterados,
        "excluidos": excluidos,
        "substituicoes_novas": novas_substituicoes,
    }


def comparar(engine_new, engine_legado, estado, dia=None) -> dict:
    dia = dia or _dia_do_dump(engine_legado)
    resultado = {
        "clientes": _clientes(engine_new, engine_legado, estado, dia),
        "equipamentos": _equipamentos(engine_new, engine_legado, estado, dia),
        "manutencoes": _manutencoes(engine_new, engine_legado, estado, dia),
        "movimentos": _movimentos(engine_new, engine_legado, estado, dia),
    }
    resumo = {
        "gerado_em": datetime.now().isoformat(timespec="seconds"),
        "dia": dia.isoformat(),
        "clientes": {k: len(v) for k, v in resultado["clientes"].items()},
        "equipamentos": {
            "novos": len(resultado["equipamentos"]["novos"]),
            "alterados": len(resultado["equipamentos"]["alterados"]),
            "excluidos": len(resultado["equipamentos"]["excluidos"]),
            "status_divergentes": len(resultado["equipamentos"]["divergentes"]),
            "status_recentes": int(resultado["equipamentos"]["divergentes"]
                                   ["status_recente"].sum())
            if len(resultado["equipamentos"]["divergentes"]) else 0,
            "status_historicos": int(
                len(resultado["equipamentos"]["divergentes"])
                - resultado["equipamentos"]["divergentes"]["status_recente"].sum())
            if len(resultado["equipamentos"]["divergentes"]) else 0,
            "status_cliente_estoque": int(resultado["equipamentos"]["divergentes"]
                                          ["cliente_estoque"].sum())
            if len(resultado["equipamentos"]["divergentes"]) else 0,
            "status_protegidos": int(resultado["equipamentos"]["divergentes"]
                                     ["movimento_local_posterior"].sum())
            if len(resultado["equipamentos"]["divergentes"]) else 0,
        },
        "manutencoes": {k: len(v) for k, v in resultado["manutencoes"].items()},
        "movimentos": {
            "novos": len(resultado["movimentos"]["novos"]),
            "alterados": len(resultado["movimentos"]["alterados"]),
            "excluidos": len(resultado["movimentos"]["excluidos"]),
            "substituicoes_novas": len(
                resultado["movimentos"]["substituicoes_novas"]),
            "novos_por_tipo": resultado["movimentos"]["novos"]
            ["tipo_nome"].value_counts().to_dict()
            if len(resultado["movimentos"]["novos"]) else {},
        },
    }
    resultado["resumo"] = resumo
    return resultado


def salvar_relatorios(resultado: dict, pasta: str | Path) -> Path:
    pasta = Path(pasta)
    pasta.mkdir(parents=True, exist_ok=True)
    for grupo, itens in resultado.items():
        if grupo == "resumo":
            continue
        for nome, df in itens.items():
            if not isinstance(df, pd.DataFrame):
                continue
            df.to_csv(pasta / f"{grupo}_{nome}.csv", index=False,
                      encoding="utf-8-sig")
    (pasta / "resumo.json").write_text(
        json.dumps(resultado["resumo"], ensure_ascii=False, indent=2),
        encoding="utf-8")
    return pasta