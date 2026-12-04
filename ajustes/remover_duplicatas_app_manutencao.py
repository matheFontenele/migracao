"""Remove duplicatas de manutenção criadas pelo app que repetem o legado.

Durante a janela do delta (04 a 12/11/2026), o app registrou de novo
manutenções que já existiam no legado migrado. O relatório de produção
conta por item, então o mesmo serviço passa a valer duas vezes e, em
alguns casos, o item novo ficou com ``technician_id=1``.

Regras de duplicidade (só para itens que NÃO vieram do legado):

A. ``texto_embutido`` — o ``details`` do item do app embute o registro
   antigo no formato ``...\\tUSUARIO\\tDD/MM/AAAA HH:MM``; casa com um item
   legado do mesmo equipamento, mesmo usuário e mesmo minuto.
B. ``detalhes_iguais`` — o ``details`` do item do app, normalizado, é
   idêntico à observação de um item legado do mesmo equipamento (mínimo
   de 20 caracteres normalizados, para evitar textos genéricos).
C. ``capa_placeholder`` — o item está numa capa que já tem item migrado e
   o seu ``details`` repete o texto da própria capa (o app criou um item
   genérico junto com a capa). Ex.: "Equipamento voltando de aluguel".

O legado equivalente precisa estar migrado (presente em ``legacy_item_map``),
senão não há registro canônico e nada é apagado.

Escopo autorizado: apaga (soft delete) apenas os duplicados com
``technician_id = 1``. Os demais candidatos são apenas listados.

Uso::

    python ajustes/remover_duplicatas_app_manutencao.py          # dry-run
    python ajustes/remover_duplicatas_app_manutencao.py --apply  # grava
"""
from __future__ import annotations

import argparse
import re
import sys
import unicodedata
from datetime import datetime
from difflib import SequenceMatcher
from pathlib import Path

import pandas as pd
from sqlalchemy import text

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config.database import obter_engines

MIN_DETALHE = 40
MIN_CAPA = 10
MAX_DIAS = 30
SIMILARIDADE = 0.90
REF_EMBUTIDA = re.compile(r"([A-Za-z0-9_.]{3,})\s+(\d{2}/\d{2}/\d{4}\s+\d{2}:\d{2})")


def chave_detalhe(valor) -> str:
    if valor is None or (isinstance(valor, float) and pd.isna(valor)):
        return ""
    texto = unicodedata.normalize("NFKD", str(valor))
    texto = texto.encode("ascii", "ignore").decode()
    return re.sub(r"[^A-Z0-9]", "", texto.upper())


def carregar(engine_new, engine_legado):
    itens = pd.read_sql(text("""
        SELECT mi.id, mi.maintenance_id, mi.technician_id,
               mi.maintenance_type_id, mi.details, mi.created_at,
               m.equipment_id, m.details AS capa_details, e.number
        FROM maintenance_items mi
        JOIN maintenances m ON m.id = mi.maintenance_id
        LEFT JOIN equipments e ON e.id = m.equipment_id
        WHERE mi.deleted_at IS NULL AND m.deleted_at IS NULL
          AND m.equipment_id IS NOT NULL
    """), engine_new)

    mapa_itens = pd.read_sql(text("""
        SELECT lm.new_item_id, lm.legacy_item_id, mi.maintenance_id
        FROM legacy_item_map lm
        JOIN maintenance_items mi ON mi.id = lm.new_item_id
    """), engine_new)

    mapa_equip = pd.read_sql(
        text("SELECT new_equipment_id, legacy_equipment_id FROM legacy_equipment_map"),
        engine_new,
    )

    legado = pd.read_sql(text("""
        SELECT li.id AS legacy_item_id, li.created_at, li.usuario_id,
               li.observacao, ls.nome AS servico,
               u.USU_NOME AS username, lm.equipamento_id
        FROM aluguel_manutencao_movimento_itens li
        JOIN aluguel_manutencao_movimento lm ON lm.id = li.manutencao_movimento_id
        LEFT JOIN aluguel_manutencao_servico ls ON ls.id = li.manutencao_servico_id
        LEFT JOIN USUARIOS u ON u.USU_ID = li.usuario_id
        WHERE li.deleted_at IS NULL AND lm.deleted_at IS NULL
          AND lm.equipamento_id IS NOT NULL
    """), engine_legado)

    return itens, mapa_itens, mapa_equip, legado


def planejar(itens, mapa_itens, mapa_equip, legado):
    migrados = {int(i) for i in mapa_itens["new_item_id"]}
    legado_migrado = {int(i) for i in mapa_itens["legacy_item_id"]}
    equip_para_legado = {
        int(r.new_equipment_id): int(r.legacy_equipment_id)
        for r in mapa_equip.itertuples(index=False)
    }

    itens_migrados_por_capa = {}
    legado_id_por_item_novo = {}
    for row in mapa_itens.itertuples(index=False):
        itens_migrados_por_capa.setdefault(int(row.maintenance_id), []).append(
            int(row.new_item_id)
        )
        legado_id_por_item_novo[int(row.new_item_id)] = int(row.legacy_item_id)

    legado = legado.copy()
    legado["created_at"] = pd.to_datetime(legado["created_at"])
    legado["stamp"] = legado["created_at"].dt.strftime("%d/%m/%Y %H:%M")
    legado["chave"] = legado["observacao"].map(chave_detalhe)
    legado["username_cf"] = legado["username"].astype(str).str.strip().str.casefold()

    por_ref, por_equip_legado, legado_por_id = {}, {}, {}
    for row in legado.itertuples(index=False):
        if int(row.legacy_item_id) not in legado_migrado:
            continue
        equip = int(row.equipamento_id)
        legado_por_id[int(row.legacy_item_id)] = row
        if row.username_cf:
            por_ref[(equip, row.username_cf, str(row.stamp))] = row
        if len(row.chave) >= MIN_DETALHE:
            por_equip_legado.setdefault(equip, []).append(row)

    candidatos = []
    for item in itens.itertuples(index=False):
        novo_id = int(item.id)
        if novo_id in migrados or pd.isna(item.equipment_id):
            continue
        legado_equip = equip_para_legado.get(int(item.equipment_id))
        if legado_equip is None:
            continue

        detalhe = str(item.details or "")
        chave_item = chave_detalhe(detalhe)
        capa_origem = itens_migrados_por_capa.get(int(item.maintenance_id))
        achados, motivo = [], None

        # A. referência embutida: usuário + data/hora do registro antigo
        for usuario, marca in REF_EMBUTIDA.findall(detalhe):
            leg = por_ref.get((legado_equip, usuario.casefold(), marca))
            if leg is not None:
                achados.append(leg)
                motivo = motivo or "texto_embutido"

        # B. mesmo serviço (texto quase igual) perto da data do item legado
        if not achados and chave_item:
            melhor, melhor_ratio = None, SIMILARIDADE
            for leg in por_equip_legado.get(legado_equip, []):
                dias = abs((pd.Timestamp(item.created_at)
                            - pd.Timestamp(leg.created_at)).days)
                if dias > MAX_DIAS:
                    continue
                ratio = SequenceMatcher(None, chave_item, leg.chave).ratio()
                if ratio >= melhor_ratio:
                    melhor, melhor_ratio = leg, ratio
            if melhor is not None:
                achados.append(melhor)
                motivo = "detalhes_iguais"

        # C. item genérico criado junto com uma capa já migrada
        if not achados and capa_origem:
            chave_capa = chave_detalhe(item.capa_details)
            if len(chave_capa) >= MIN_CAPA and chave_item == chave_capa:
                legado_do_item = legado_id_por_item_novo.get(capa_origem[0])
                leg = legado_por_id.get(legado_do_item)
                if leg is not None:
                    achados.append(leg)
                    motivo = "capa_placeholder"

        if not achados:
            continue

        candidatos.append({
            "new_item_id": novo_id,
            "created_at": pd.Timestamp(item.created_at).strftime("%Y-%m-%d %H:%M:%S"),
            "equipment_number": item.number,
            "technician_id": int(item.technician_id) if pd.notna(item.technician_id) else None,
            "legacy_item_ids": ",".join(str(int(x.legacy_item_id)) for x in achados),
            "legacy_technicians": ",".join(
                str(x.username) for x in achados if pd.notna(x.username)
            ),
            "motivo": motivo,
            "details": detalhe[:120],
        })
    return candidatos


def aplicar(engine_new, ids):
    if not ids:
        return 0
    with engine_new.begin() as conn:
        resultado = conn.execute(text("""
            UPDATE maintenance_items SET deleted_at = NOW()
            WHERE id IN :ids AND deleted_at IS NULL
        """).bindparams(ids=tuple(ids)))
    return int(resultado.rowcount or 0)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Remove duplicatas de manutenção criadas pelo app (dry-run)."
    )
    parser.add_argument("--apply", action="store_true", help="grava o soft delete")
    args = parser.parse_args(argv)

    engine_new, engine_legado = obter_engines()
    itens, mapa_itens, mapa_equip, legado = carregar(engine_new, engine_legado)
    candidatos = planejar(itens, mapa_itens, mapa_equip, legado)
    autorizados = [c["new_item_id"] for c in candidatos if c["technician_id"] == 1]
    fora_escopo = [c for c in candidatos if c["technician_id"] != 1]

    print(f"🔎 itens do app duplicando o legado: {len(candidatos)}")
    print(f"   no escopo (technician_id=1) .....: {len(autorizados)}")
    print(f"   fora do escopo (só relatório) ....: {len(fora_escopo)}")
    for c in candidatos:
        marca = "APAGAR" if c["technician_id"] == 1 else "listar"
        print(f"   [{marca}] {c['new_item_id']} {c['created_at']} eq={c['equipment_number']} "
              f"tech={c['technician_id']} legado={c['legacy_item_ids']} ({c['motivo']})")

    if args.apply:
        print(f"\n🗑️  apagados: {aplicar(engine_new, autorizados)}")
    else:
        print("\n⚠️  DRY-RUN: nada foi gravado. Use --apply após revisar.")

    destino = Path("ajustes/relatorio_duplicatas_app_" +
                   datetime.now().strftime("%Y%m%d_%H%M%S"))
    destino.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(candidatos).to_csv(destino / "candidatos.csv", index=False)
    print(f"📄 Relatório em {destino}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
