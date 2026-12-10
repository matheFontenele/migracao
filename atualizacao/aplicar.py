"""Aplicação das diferenças da atualização diária.

Primeira fase: somente status de equipamentos com mudança **dentro do dia do
dump** e sem proteção (cliente-estoque ou movimento local posterior). As demais
entidades entram nas próximas fases, sempre sob ``--aplicar``.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pandas as pd
from sqlalchemy import text


def aplicar_status(engine_new, resultado: dict, pasta: str | Path) -> dict:
    divergentes = resultado["equipamentos"]["divergentes"]
    if not len(divergentes):
        return {"aplicados": 0, "ignorados": 0}

    mascara = (
        divergentes["status_recente"].astype(bool)
        & ~divergentes["movimento_local_posterior"].astype(bool)
        & ~divergentes["cliente_estoque"].astype(bool)
        & divergentes["classificacao"].eq("DIVERGENTE")
    )
    alvo = divergentes[mascara].copy()
    ignorados = len(divergentes) - len(alvo)
    if not len(alvo):
        return {"aplicados": 0, "ignorados": ignorados}

    atualizacoes = [
        {"equipment_id": int(row["equipment_id"]),
         "status_id": int(row["status_esperado_id"])}
        for _, row in alvo.iterrows()
        if pd.notna(row["status_esperado_id"])
    ]
    with engine_new.begin() as conn:
        for item in atualizacoes:
            conn.execute(text(
                "UPDATE equipments SET status_id=:status_id "
                "WHERE id=:equipment_id"), item)

    pasta = Path(pasta)
    pasta.mkdir(parents=True, exist_ok=True)
    log = pasta / ("status_aplicados_"
                   + datetime.now().strftime("%Y%m%d_%H%M%S") + ".csv")
    alvo.to_csv(log, index=False, encoding="utf-8-sig")
    return {"aplicados": len(atualizacoes), "ignorados": ignorados,
            "log": str(log)}