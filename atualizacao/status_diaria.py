"""Status de equipamentos e exclusões da atualização diária (leitura limitada).

Diferente do ``diff`` (que varre as tabelas inteiras do legado), aqui só se lê
o que mudou no dia: equipamentos com ``updated_at >= dia`` ou excluídos no dia.
O status esperado vem do ``MAPA_STATUS`` (situacao_id do legado); a aplicação
respeita cliente-estoque e movimento local posterior, igual à fase base.
Exclusão = equipamento apagado no legado (situação 10 + ``deleted_at``).
"""
from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

import pandas as pd
from sqlalchemy import bindparam, text

from comparar_status_equipamentos import MAPA_STATUS
from config.config import CLIENTES_ESTOQUE

from .aplicar import aplicar_status


def _mapa_equipamentos(conn) -> dict[int, int]:
    return {
        int(leg): int(novo)
        for leg, novo in conn.execute(text(
            "SELECT legacy_equipment_id, new_equipment_id FROM legacy_equipment_map"
        )).all()
    }


def coletar(engine_new, engine_legado, dia: date) -> dict:
    """Monta os DataFrames de status divergente e de exclusões do dia."""
    with engine_legado.connect() as c:
        legado = c.execute(text("""
            SELECT id, numero, situacao_id, data_locacao, updated_at, deleted_at
            FROM aluguel_equipamentos
            WHERE updated_at >= :dia
               OR (deleted_at IS NOT NULL AND deleted_at >= :dia)
        """), {"dia": dia}).mappings().all()

    if not legado:
        return {"divergentes": pd.DataFrame(), "exclusoes": pd.DataFrame(),
                "novos": pd.DataFrame(), "restauros": pd.DataFrame()}

    ids_legado = [int(r["id"]) for r in legado]
    with engine_new.connect() as c:
        mapa = _mapa_equipamentos(c)
        novo = pd.read_sql(text(
            "SELECT id, status_id, deleted_at FROM equipments"), c).set_index("id")
        exp = bindparam("ids", expanding=True)
        ultimo_mov = pd.read_sql(text("""
            SELECT mi.equipment_id, MAX(m.movement_date) AS ultimo
            FROM movement_items mi JOIN movements m ON m.id = mi.movement_id
            WHERE m.deleted_at IS NULL AND mi.equipment_id IN :ids
            GROUP BY mi.equipment_id
        """).bindparams(exp), c, params={"ids": ids_legado})
        ultimo_mov = ultimo_mov.set_index("equipment_id")["ultimo"] \
            if len(ultimo_mov) else pd.Series(dtype="datetime64[ns]")

    # Último cliente do legado por equipamento (só os do dia) — para cliente-estoque.
    with engine_legado.connect() as c:
        mov = c.execute(text("""
            SELECT mi.equipamento_id, m.cliente_id
            FROM aluguel_movimento m
            JOIN aluguel_movimento_itens mi ON mi.movimento_id = m.id
            WHERE m.deleted_at IS NULL AND mi.deleted_at IS NULL
              AND mi.equipamento_id IN :ids
            ORDER BY m.data, m.id
        """).bindparams(bindparam("ids", expanding=True)),
            {"ids": ids_legado}).all()
    ultimo_cli = {}
    for eq, cli in mov:
        if cli is not None:
            ultimo_cli[int(eq)] = int(cli)   # ordenado: fica o último

    divergentes = []
    exclusoes = []
    restauros = []
    for r in legado:
        eq_novo = mapa.get(int(r["id"]), int(r["id"]))
        atual = novo.loc[eq_novo] if eq_novo in novo.index else None
        if atual is None:
            continue
        deleted_legado = r["deleted_at"]
        # Baixado no legado = situacao 10 (mesmo com deleted_at nulo) ou
        # qualquer deleted_at preenchido -> baixa no refatorado, igual à base.
        baixado = (r["situacao_id"] is not None
                   and int(r["situacao_id"]) == 10)
        if baixado or deleted_legado is not None:
            if pd.isna(atual["deleted_at"]):
                exclusoes.append({
                    "equipment_id": eq_novo,
                    "tombo": r["numero"],
                    "situacao_legado_id": r["situacao_id"],
                    "deleted_at": (deleted_legado if deleted_legado is not None
                                   else datetime.now()),
                })
            continue

        # Legado NÃO está baixado: se o local estava apagado, restaura.
        if pd.notna(atual["deleted_at"]):
            esperado_restauro = MAPA_STATUS.get(int(r["situacao_id"])) \
                if r["situacao_id"] is not None else None
            restauros.append({
                "equipment_id": eq_novo,
                "tombo": r["numero"],
                "situacao_legado_id": r["situacao_id"],
                "status_esperado_id": esperado_restauro
                if esperado_restauro is not None else 1,
            })
            continue

        esperado = MAPA_STATUS.get(int(r["situacao_id"])) \
            if r["situacao_id"] is not None else None
        if esperado is None:
            continue
        if int(atual["status_id"] or 0) == esperado:
            continue

        referencia = r["data_locacao"] if r["data_locacao"] is not None \
            else r["updated_at"]
        mov_local = ultimo_mov.get(eq_novo)
        protegido = bool(pd.notna(mov_local) and referencia is not None
                         and mov_local > referencia)
        cli = ultimo_cli.get(int(r["id"]))
        divergentes.append({
            "equipment_id": eq_novo,
            "tombo": r["numero"],
            "situacao_legado_id": r["situacao_id"],
            "status_atual_id": atual["status_id"],
            "status_esperado_id": esperado,
            "classificacao": "DIVERGENTE",
            "movimento_local_posterior": protegido,
            "status_recente": True,
            "cliente_estoque": bool(cli is not None and cli in CLIENTES_ESTOQUE),
        })

    return {
        "divergentes": pd.DataFrame(divergentes),
        "exclusoes": pd.DataFrame(exclusoes),
        "novos": pd.DataFrame(),
        "restauros": pd.DataFrame(restauros),
    }


def aplicar_exclusoes(engine_new, exclusoes: pd.DataFrame) -> int:
    if not len(exclusoes):
        return 0
    with engine_new.begin() as conn:
        for _, row in exclusoes.iterrows():
            conn.execute(text(
                "UPDATE equipments SET status_id=9, deleted_at=:del, updated_at=:agora "
                "WHERE id=:eid AND deleted_at IS NULL"),
                {"del": row["deleted_at"], "agora": datetime.now(),
                 "eid": int(row["equipment_id"])})
    return len(exclusoes)


def aplicar_restauros(engine_new, restauros: pd.DataFrame) -> int:
    if not len(restauros):
        return 0
    with engine_new.begin() as conn:
        for _, row in restauros.iterrows():
            conn.execute(text(
                "UPDATE equipments SET status_id=:status, deleted_at=NULL, "
                "updated_at=:agora WHERE id=:eid AND deleted_at IS NOT NULL"),
                {"status": int(row["status_esperado_id"]), "agora": datetime.now(),
                 "eid": int(row["equipment_id"])})
    return len(restauros)


def aplicar(engine_new, engine_legado, dia: date, pasta: str | Path,
            aplicar_mudancas: bool = True) -> dict:
    coletado = coletar(engine_new, engine_legado, dia)
    resumo = {
        "divergentes": int(len(coletado["divergentes"])),
        "exclusoes": int(len(coletado["exclusoes"])),
        "restauros": int(len(coletado["restauros"])),
    }
    if not aplicar_mudancas:
        return resumo
    if len(coletado["exclusoes"]):
        resumo["excluidos"] = aplicar_exclusoes(engine_new, coletado["exclusoes"])
    if len(coletado["restauros"]):
        resumo["restaurados"] = aplicar_restauros(engine_new, coletado["restauros"])
    if len(coletado["divergentes"]):
        resumo.update(aplicar_status(
            engine_new, {"equipamentos": {"divergentes": coletado["divergentes"]}},
            pasta))
    return resumo
