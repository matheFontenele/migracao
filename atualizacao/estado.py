"""Estado persistente da atualização diária (watermarks e mapa de movimentos).

O banco migrado não guarda o id legado de cada movimento (os ids novos são
sequenciais). Para detectar edições/exclusões com segurança, a atualização
diária mantém:

* ``legacy_sync_state``: último ``id`` e ``updated_at`` processados por tabela
  de origem;
* ``legacy_movement_map``: vínculo explícito movimento legado -> movimento novo,
  reconstruído a partir dos ``details`` gravados pela migração inicial.
"""
from __future__ import annotations

import re
from datetime import datetime

from sqlalchemy import text

# (coluna id, coluna de atualização) por tabela do legado que alimenta a
# atualização diária. Tabelas sem ``updated_at`` só admitem detecção de
# inserção/exclusão por id.
FONTES = {
    "aluguel_clientes": ("id", "updated_at"),
    "aluguel_equipamentos": ("id", "updated_at"),
    "aluguel_movimento": ("id", "updated_at"),
    "aluguel_movimento_itens": ("id", "updated_at"),
    "aluguel_substituicao": ("id", None),
    "aluguel_manutencao_movimento": ("id", "updated_at"),
    "aluguel_mantencao_equipamentos": ("id", "updated_at"),
}

DDL_ESTADO = """
CREATE TABLE IF NOT EXISTS legacy_sync_state (
    fonte VARCHAR(64) NOT NULL PRIMARY KEY,
    ultimo_id BIGINT NOT NULL DEFAULT 0,
    ultimo_updated_at DATETIME NULL,
    atualizado_em DATETIME NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""

DDL_MAPA = """
CREATE TABLE IF NOT EXISTS legacy_movement_map (
    legacy_kind VARCHAR(32) NOT NULL,
    legacy_id BIGINT NOT NULL,
    new_movement_id BIGINT NOT NULL,
    created_at DATETIME NOT NULL,
    PRIMARY KEY (legacy_kind, legacy_id),
    KEY idx_new_movement (new_movement_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""

_RE_ALUGUEL = re.compile(r"registro legado (\d+)", re.IGNORECASE)
_RE_ALUGUEL_PASSADO = re.compile(
    r"Aluguel Passado - Origem da Substituição:\s*(\d+)", re.IGNORECASE)
_RE_SUBST = re.compile(
    r"Substituição Legado:\s*(\d+)\s*\(devolução\s*(\d+)"
    r"(?:\s*/\s*envio\s*(\d+))?\)", re.IGNORECASE)
_RE_SUBST_ENVIO = re.compile(
    r"Envio da Substituição Legado:\s*(\d+)", re.IGNORECASE)


def garantir_tabelas(engine_new) -> None:
    with engine_new.begin() as conn:
        conn.execute(text(DDL_ESTADO))
        conn.execute(text(DDL_MAPA))


def carregar_estado(engine_new) -> dict[str, dict]:
    with engine_new.connect() as conn:
        linhas = conn.execute(text(
            "SELECT fonte, ultimo_id, ultimo_updated_at FROM legacy_sync_state"
        )).mappings().all()
    return {r["fonte"]: dict(r) for r in linhas}


def gravar_estado(engine_new, fonte: str, ultimo_id: int,
                  ultimo_updated_at: datetime | None) -> None:
    valores = {
        "fonte": fonte,
        "ultimo_id": int(ultimo_id or 0),
        "ultimo_updated_at": ultimo_updated_at,
        "agora": datetime.now(),
    }
    with engine_new.begin() as conn:
        # SQLite (testes) não conhece ``ON DUPLICATE KEY UPDATE``.
        if conn.dialect.name == "sqlite":
            conn.execute(text("""
                INSERT INTO legacy_sync_state
                    (fonte, ultimo_id, ultimo_updated_at, atualizado_em)
                VALUES (:fonte, :ultimo_id, :ultimo_updated_at, :agora)
                ON CONFLICT(fonte) DO UPDATE SET
                    ultimo_id = excluded.ultimo_id,
                    ultimo_updated_at = excluded.ultimo_updated_at,
                    atualizado_em = excluded.atualizado_em
            """), valores)
            return
        conn.execute(text("""
            INSERT INTO legacy_sync_state
                (fonte, ultimo_id, ultimo_updated_at, atualizado_em)
            VALUES (:fonte, :ultimo_id, :ultimo_updated_at, :agora)
            ON DUPLICATE KEY UPDATE
                ultimo_id = VALUES(ultimo_id),
                ultimo_updated_at = VALUES(ultimo_updated_at),
                atualizado_em = VALUES(atualizado_em)
        """), valores)


def inicializar_estado(engine_new, engine_legado, forcar: bool = False) -> dict:
    """Marca o dump atual como já processado (ponto de partida da diária)."""
    garantir_tabelas(engine_new)
    existente = carregar_estado(engine_new)
    if existente and not forcar:
        raise RuntimeError(
            "legacy_sync_state já inicializado; use --forcar para recriar o "
            "ponto de partida (pode reprocessar dados).")

    agora = datetime.now()
    with engine_legado.connect() as legado, engine_new.begin() as novo:
        for fonte, (coluna_id, coluna_upd) in FONTES.items():
            try:
                row = legado.execute(text(
                    f"SELECT MAX(`{coluna_id}`) AS ultimo_id"
                    + (f", MAX(`{coluna_upd}`) AS ultimo_upd" if coluna_upd else "")
                    + f" FROM `{fonte}`"
                )).mappings().first()
            except Exception as erro:  # tabela vazia/ausente não deve travar
                print(f"⚠️  {fonte}: ignorada ({erro})")
                continue
            ultimo_id = int(row["ultimo_id"] or 0)
            ultimo_upd = row.get("ultimo_upd") if coluna_upd else None
            novo.execute(text("""
                INSERT INTO legacy_sync_state
                    (fonte, ultimo_id, ultimo_updated_at, atualizado_em)
                VALUES (:fonte, :ultimo_id, :ultimo_upd, :agora)
                ON DUPLICATE KEY UPDATE
                    ultimo_id = VALUES(ultimo_id),
                    ultimo_updated_at = VALUES(ultimo_updated_at),
                    atualizado_em = VALUES(atualizado_em)
            """), {"fonte": fonte, "ultimo_id": ultimo_id,
                   "ultimo_upd": ultimo_upd, "agora": agora})
    return carregar_estado(engine_new)


def validar_dump(engine_legado, estado: dict) -> list[str]:
    """Recusa rodar se o dump atual for anterior ao já processado.

    O dump é um snapshot completo: se o MAX(id) de qualquer fonte ficou atrás
    do watermark, o arquivo carregado não é uma evolução do anterior. Rodar
    assim pularia registros e poderia aplicar status de um retrato velho.
    """
    problemas = []
    with engine_legado.connect() as conn:
        for fonte, (coluna_id, _) in FONTES.items():
            atual = conn.execute(text(
                f"SELECT COALESCE(MAX(`{coluna_id}`), 0) FROM `{fonte}`"
            )).scalar()
            esperado = int((estado.get(fonte) or {}).get("ultimo_id") or 0)
            if int(atual or 0) < esperado:
                problemas.append(
                    f"{fonte}: dump atual max(id)={int(atual or 0)} < "
                    f"watermark {esperado}")
    return problemas


def carregar_mapa_movimentos(engine_new) -> dict[tuple[str, int], int]:
    with engine_new.connect() as conn:
        linhas = conn.execute(text(
            "SELECT legacy_kind, legacy_id, new_movement_id "
            "FROM legacy_movement_map"
        )).mappings().all()
    return {(r["legacy_kind"], int(r["legacy_id"])): int(r["new_movement_id"])
            for r in linhas}


def extrair_vinculos(details) -> list[tuple[str, int]]:
    """Extrai (tipo, id legado) do texto de ``movements.details``."""
    texto = str(details or "")
    achados: list[tuple[str, int]] = []

    m = _RE_ALUGUEL.search(texto)
    if m:
        achados.append(("aluguel", int(m.group(1))))
    m = _RE_ALUGUEL_PASSADO.search(texto)
    if m:
        achados.append(("aluguel_historico", int(m.group(1))))
    m = _RE_SUBST.search(texto)
    if m:
        achados.append(("substituicao", int(m.group(1))))
        achados.append(("substituicao_dev", int(m.group(2))))
        if m.group(3):
            achados.append(("substituicao_env", int(m.group(3))))
    m = _RE_SUBST_ENVIO.search(texto)
    if m:
        achados.append(("substituicao_envio", int(m.group(1))))
    return achados


def _inserir_mapa(conn, pares) -> int:
    if not pares:
        return 0
    agora = datetime.now()
    conn.execute(text("""
        INSERT IGNORE INTO legacy_movement_map
            (legacy_kind, legacy_id, new_movement_id, created_at)
        VALUES (:kind, :legacy_id, :new_id, :agora)
    """), [{"kind": k, "legacy_id": int(l), "new_id": int(n), "agora": agora}
           for k, l, n in pares])
    return len(pares)


def _mapa_equipamento_reverso(conn) -> dict[int, int]:
    linhas = conn.execute(text(
        "SELECT new_equipment_id, legacy_equipment_id FROM legacy_equipment_map"
    )).all()
    return {int(novo): int(legado) for novo, legado in linhas}


def _reconstruir_por_chave_natural(conn, engine_legado) -> tuple[int, int]:
    """Liga devolução/reserva/aluguel histórico por equipamento + data + tipo."""
    novos = conn.execute(text("""
        SELECT m.id AS new_id, m.details, m.movement_date,
               MIN(mi.equipment_id) AS equipment_id
        FROM movements m
        JOIN movement_items mi ON mi.movement_id = m.id
        WHERE m.details LIKE 'Migração: Devolução%'
           OR m.details LIKE 'Migração (Reconstrução)%'
           OR m.details LIKE 'Migração - Reserva%'
        GROUP BY m.id, m.details, m.movement_date
    """)).mappings().all()
    if not novos:
        return 0, 0

    reverse = _mapa_equipamento_reverso(conn)
    with engine_legado.connect() as legado:
        legados = legado.execute(text("""
            SELECT m.id, m.tipo_id, DATE(m.data) AS dia,
                   MIN(mi.equipamento_id) AS equipment_id
            FROM aluguel_movimento m
            JOIN aluguel_movimento_itens mi ON mi.movimento_id = m.id
            WHERE m.deleted_at IS NULL AND mi.deleted_at IS NULL
              AND m.tipo_id IN (1, 2, 5, 7)
            GROUP BY m.id, m.tipo_id, DATE(m.data)
        """)).mappings().all()

    por_chave: dict[tuple[int, str, int], list[int]] = {}
    for leg in legados:
        if leg["equipment_id"] is None:
            continue
        tipo = int(leg["tipo_id"])
        chave_tipo = {
            1: "aluguel_historico", 5: "aluguel_historico",
            2: "devolucao", 7: "reserva",
        }.get(tipo)
        if not chave_tipo:
            continue
        dia = leg["dia"].isoformat() if leg["dia"] else ""
        por_chave.setdefault(
            (int(leg["equipment_id"]), chave_tipo, dia), []).append(int(leg["id"]))

    pares = []
    ambiguos = 0
    for novo in novos:
        novo_eq = novo["equipment_id"]
        if novo_eq is None:
            continue
        legado_eq = reverse.get(int(novo_eq), int(novo_eq))
        detalhe = str(novo["details"] or "")
        if detalhe.startswith("Migração: Devolução"):
            kind = "devolucao"
        elif detalhe.startswith("Migração (Reconstrução)"):
            kind = "aluguel_historico"
        else:
            kind = "reserva"
        dia = novo["movement_date"].date().isoformat() if novo["movement_date"] else ""
        candidatos = por_chave.get((legado_eq, kind, dia), [])
        if len(candidatos) == 1:
            pares.append((kind, candidatos[0], int(novo["new_id"])))
        elif len(candidatos) > 1:
            ambiguos += 1
    return _inserir_mapa(conn, pares), ambiguos


def reconstruir_mapa_movimentos(engine_new, engine_legado) -> dict:
    """(Re)constrói o vínculo movimento legado -> novo a partir dos details."""
    garantir_tabelas(engine_new)
    pares = []
    with engine_new.connect() as conn:
        movimentos = conn.execute(text(
            "SELECT id, details FROM movements WHERE details IS NOT NULL"
        )).mappings().all()
    for mov in movimentos:
        for kind, legacy_id in extrair_vinculos(mov["details"]):
            pares.append((kind, legacy_id, int(mov["id"])))

    with engine_new.begin() as conn:
        inseridos = _inserir_mapa(conn, pares)
        natural, ambiguos = _reconstruir_por_chave_natural(conn, engine_legado)

    return {
        "detalhes": inseridos,
        "chave_natural": natural,
        "ambiguos": ambiguos,
        "total": len(carregar_mapa_movimentos(engine_new)),
    }