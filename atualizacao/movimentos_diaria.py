"""Aplicação diária de movimentos e manutenções a partir do legado.

Reusa os módulos da migração base **escopados por id** (atributo
``somente_ids``): em vez de varrer todo o histórico, cada módulo processa
apenas os movimentos/manutenções do dia, gerando a mesma cadeia
OS + movement + movement_items + shipments/volumes + equipment_history.

Somente leitura no legado; escrita apenas no banco novo (local por padrão).
"""
from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

from sqlalchemy import bindparam, text

from movimentos.migracao_movimentos import (
    BaseMigracaoMovimento,
    carregar_dados_compartilhados,
    descobrir_id_organizacao_destino,
    limpar_codigo,
)
from movimentos import migracao_substituicao as _subst_mod
from movimentos.migracao_substituicao import MigracaoSubstituicao
from movimentos.migracao_devolucao import MigracaoDevolucao
from movimentos.migracao_reserva import MigracaoReserva
from movimentos.migracao_manutencao import MigracaoManutencao

from .estado import carregar_estado, gravar_estado
from .equipamentos_diaria import aplicar as aplicar_equipamentos

# Tipos de ``aluguel_movimento`` que viram movimento no refatorado.
# 6 (Transferência) fica de fora de propósito: é mudança de organização do
# equipamento, sem movimento/OS/carregamento.
TIPOS_MOVIMENTO = (1, 2, 3, 5, 7)


def movimentos_novos(engine_legado, estado) -> dict[int, set[int]]:
    """Ids de ``aluguel_movimento`` acima do watermark, agrupados por tipo."""
    wm = int((estado.get("aluguel_movimento") or {}).get("ultimo_id") or 0)
    with engine_legado.connect() as c:
        linhas = c.execute(text(f"""
            SELECT id, tipo_id FROM aluguel_movimento
            WHERE id > :wm AND deleted_at IS NULL
              AND tipo_id IN {TIPOS_MOVIMENTO}
        """), {"wm": wm}).all()
    por_tipo: dict[int, set[int]] = {}
    for mov_id, tipo in linhas:
        por_tipo.setdefault(int(tipo), set()).add(int(mov_id))
    return por_tipo


def manutencoes_novas(engine_legado, estado) -> set[int]:
    wm = int((estado.get("aluguel_manutencao_movimento") or {}).get("ultimo_id") or 0)
    with engine_legado.connect() as c:
        return {
            int(r[0]) for r in c.execute(text(
                "SELECT id FROM aluguel_manutencao_movimento "
                "WHERE id > :wm AND deleted_at IS NULL"), {"wm": wm}).all()
        }


def equipamentos_novos(engine_legado, estado) -> set[int]:
    """Ids de ``aluguel_equipamentos`` acima do watermark (equipamentos novos)."""
    wm = int((estado.get("aluguel_equipamentos") or {}).get("ultimo_id") or 0)
    with engine_legado.connect() as c:
        return {
            int(r[0]) for r in c.execute(text(
                "SELECT id FROM aluguel_equipamentos WHERE id > :wm"),
                {"wm": wm}).all()
        }


def _precarregar_capas(engine_new) -> dict:
    """Mapa número legado -> capa existente (id + itens por equipamento).

    Na migração base os módulos compartilham ``mapa_capas_por_numero`` durante a
    mesma execução, então a substituição reaproveita a capa que o aluguel criou.
    A diária roda os módulos isolados: sem pré-carregar do banco, uma
    reconstrução de aluguel histórico (ou qualquer capa já existente) criaria
    uma capa DUPLICADA com o mesmo ``number``.
    """
    with engine_new.connect() as conn:
        linhas = conn.execute(text("""
            SELECT m.number AS legado, m.id AS nova_capa,
                   mi.equipment_id AS eq, mi.id AS mov_item_id,
                   soi.id AS so_item_id
            FROM movements m
            JOIN movement_items mi ON mi.movement_id = m.id
            LEFT JOIN service_order_items soi
                   ON soi.service_order_id = m.id
                  AND soi.equipment_id = mi.equipment_id
            WHERE m.number IS NOT NULL
        """)).all()
    mapa: dict = {}
    for legado, nova_capa, eq, mov_item_id, so_item_id in linhas:
        registro = mapa.setdefault(
            int(legado), {"id": int(nova_capa), "itens": {}})
        if eq is not None:
            registro["itens"][int(eq)] = (
                int(so_item_id) if so_item_id is not None else None,
                int(mov_item_id),
            )
    return mapa


def _aplicar_aluguel(engine_new, engine_legado, dados, ids: set[int]) -> int:
    """Cria o movimento de Aluguel avulso (tipo 7) do dia direto do legado.

    A diária não usa Parquet/Equipamentos-para-Contratos: o aluguel entra sem
    vínculo de item de contrato (``contrato_item_id=None``). Gera a mesma
    cadeia da base via ``BaseMigracaoMovimento`` (OS + movement + shipment +
    equipment_history) e reaproveita capas já existentes pelo ``number``.
    """
    ids = {int(i) for i in ids}
    if not ids:
        return 0
    with engine_new.connect() as c:
        validos = {int(r[0]) for r in c.execute(text(
            "SELECT id FROM equipments WHERE deleted_at IS NULL")).all()}
    with engine_legado.connect() as c:
        movs = c.execute(text("""
            SELECT id, cliente_id, orgao_id, data, usuario_id
            FROM aluguel_movimento
            WHERE id IN :ids AND deleted_at IS NULL AND tipo_id = 1
        """).bindparams(bindparam("ids", expanding=True)),
            {"ids": list(ids)}).mappings().all()
        itens_rows = c.execute(text("""
            SELECT mi.movimento_id, e.numero AS tombo
            FROM aluguel_movimento_itens mi
            JOIN aluguel_equipamentos e ON e.id = mi.equipamento_id
            WHERE mi.movimento_id IN :ids AND mi.deleted_at IS NULL
        """).bindparams(bindparam("ids", expanding=True)),
            {"ids": list(ids)}).all()

    # O equipamento do refatorado é resolvido pelo TOMBO (``number``), nunca
    # pelo id: os ids do legado podem colidir com equipamentos criados pelo
    # próprio app (ex.: entrada para cadastro de tombos). Mesma convenção já
    # usada por manutenção/reserva (``dict_equip_ref_por_number``).
    mapa_tombo = dados["dict_equip_ref_por_number"]
    itens: dict[int, list[str]] = {}
    for mov_id, tombo in itens_rows:
        if tombo is not None:
            itens.setdefault(int(mov_id), []).append(limpar_codigo(tombo))

    base = BaseMigracaoMovimento(engine_new, engine_legado, dados, start_counter=1)
    criados = 0
    for mov in movs:
        cli = mov["cliente_id"]
        if cli is None:
            continue
        cli = int(cli)
        recipient = dados["dict_cliente_adress"].get(cli)
        endereco = dados["dict_endereco_por_legacy_client"].get(cli)
        if not recipient or not endereco:
            continue
        org = descobrir_id_organizacao_destino(mov["orgao_id"])
        for tombo in itens.get(int(mov["id"]), []):
            novo_eq = mapa_tombo.get(tombo)
            if novo_eq is None or novo_eq not in validos:
                continue
            base.registrar_movimento(
                id_final=int(mov["id"]),
                recipient_id=int(recipient),
                cliente_final_address_id=int(endereco),
                usuario_id=int(mov["usuario_id"] or 0),
                mov_date=mov["data"],
                deleted_at_mov=None,
                contrato_id=None,
                organization_id=org,
                contrato_item_id=None,
                equipment_id_ref=int(novo_eq),
                tipo_movimento_id=7,
                status_shipment=2,
                operation_type="AVULSO",
                status_equipment_id=2,
                history_reason="SHIPPING_CONFIRMED_SEPARATE",
                is_exchange=False,
                details_capa="Migração diária: Aluguel (legado)",
                details_item="Alugado (diária, avulso)",
            )
            criados += 1

    if base.servicos_mestre or base.movimento_itens_mestre:
        base.salvar_movimentos_banco()
    return criados


def aplicar(engine_new, engine_legado) -> dict:
    """Processa os movimentos/manutenções do dia. Devolve o resumo do que rodou.

    Não decide janela de dia: usa os watermarks de ``legacy_sync_state`` (id >
    watermark). Rode ``--reconstruir-mapa`` antes para o mapa legado->novo.
    """
    estado = carregar_estado(engine_new)
    por_tipo = movimentos_novos(engine_legado, estado)
    ids_manut = manutencoes_novas(engine_legado, estado)
    eq_ids = equipamentos_novos(engine_legado, estado)
    return _executar(engine_new, engine_legado, por_tipo, ids_manut, eq_ids,
                     avancar_watermark=True)

def aplicar_ids(engine_new, engine_legado, ids: set[int]) -> dict:
    """Reaplica movimentos por id explícito, sem mexer nos watermarks.

    Reprocessa movimentos que a diária pulou (ex.: cliente sem endereço) depois
    de ``clientes_diaria`` criar o vínculo. Não toca manutenções/equipamentos.
    """
    ids = {int(i) for i in ids}
    por_tipo: dict[int, set[int]] = {}
    if ids:
        with engine_legado.connect() as c:
            linhas = c.execute(text(
                "SELECT id, tipo_id FROM aluguel_movimento "
                "WHERE id IN :ids AND deleted_at IS NULL "
                f"AND tipo_id IN {TIPOS_MOVIMENTO}"
            ).bindparams(bindparam("ids", expanding=True)),
                {"ids": list(ids)}).all()
        for mov_id, tipo in linhas:
            por_tipo.setdefault(int(tipo), set()).add(int(mov_id))
    return _executar(engine_new, engine_legado, por_tipo, set(), set(),
                     avancar_watermark=False)

def _executar(engine_new, engine_legado, por_tipo: dict[int, set[int]],
              ids_manut: set[int], eq_ids: set[int],
              avancar_watermark: bool) -> dict:
    """Aplica movimentos/manutenções já selecionados. Preserva a ordem atual."""
    resumo = {
        "movimentos_por_tipo": {t: sorted(v) for t, v in sorted(por_tipo.items())},
        "manutencoes": sorted(ids_manut),
        "equipamentos": sorted(eq_ids),
        "modulos": [],
    }

    if eq_ids:
        criados = aplicar_equipamentos(engine_new, engine_legado, eq_ids)
        resumo["modulos"].append(("equipamentos", sorted(eq_ids)))
        resumo["equipamentos_criados"] = criados
        # Avança o watermark só após a fase concluir (exceção propaga antes).
        if avancar_watermark:
            gravar_estado(engine_new, "aluguel_equipamentos", max(eq_ids), None)

    precisa_dados = any(por_tipo.get(t) for t in (1, 2, 3, 5, 7)) or ids_manut
    if not precisa_dados:
        return resumo

    dados = carregar_dados_compartilhados(engine_legado, engine_new)
    # Reaproveita capas já existentes (evita `number` duplicado em
    # reconstruções, ex.: aluguel histórico da substituição).
    dados["mapa_capas_por_numero"] = _precarregar_capas(engine_new)

    # A diária não usa o Parquet: ele é artefato da carga base e a decisão de
    # contrato dos ciclos do dia vem do legado/endereço. Apontar a pasta para
    # um diretório vazio evita a varredura global do Parquet (tombos_parquet)
    # contra o legado de produção.
    _parquet_original = _subst_mod.PASTA_PARQUETS
    _subst_mod.PASTA_PARQUETS = "/tmp/opencode/_diaria_sem_parquet"

    # Ordem igual à do orquestrador base: substituição primeiro (o aluguel
    # histórico dela reaproveita a capa), depois reserva/devolução/manutenção.
    try:
        if por_tipo.get(1):
            _aplicar_aluguel(engine_new, engine_legado, dados, por_tipo[1])
            resumo["modulos"].append(("aluguel", sorted(por_tipo[1])))

        ids_subst = por_tipo.get(3, set()) | por_tipo.get(5, set())
        if ids_subst:
            modulo = MigracaoSubstituicao(engine_new, engine_legado, dados,
                                          start_counter=900000)
            modulo.somente_ids = ids_subst
            modulo.executar()
            resumo["modulos"].append(("substituicao", sorted(ids_subst)))

        if por_tipo.get(7):
            modulo = MigracaoReserva(engine_new, engine_legado, dados,
                                     start_counter=500000)
            modulo.somente_ids = por_tipo[7]
            modulo.executar()
            resumo["modulos"].append(("reserva", sorted(por_tipo[7])))

        if por_tipo.get(2):
            modulo = MigracaoDevolucao(engine_new, engine_legado, dados,
                                       start_counter=800000)
            modulo.somente_ids = por_tipo[2]
            modulo.executar()
            resumo["modulos"].append(("devolucao", sorted(por_tipo[2])))

        # Watermark só avança com todas as fases de movimento concluídas.
        todos_ids = {i for ids in por_tipo.values() for i in ids}
        if todos_ids and avancar_watermark:
            gravar_estado(engine_new, "aluguel_movimento", max(todos_ids), None)

        if ids_manut:
            modulo = MigracaoManutencao(engine_new, engine_legado, dados)
            modulo.somente_ids = ids_manut
            modulo.executar()
            resumo["modulos"].append(("manutencao", sorted(ids_manut)))
            if avancar_watermark:
                gravar_estado(engine_new, "aluguel_manutencao_movimento",
                              max(ids_manut), None)
    finally:
        _subst_mod.PASTA_PARQUETS = _parquet_original

    return resumo
