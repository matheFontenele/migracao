"""Atualização diária de equipamentos: cria no refatorado os equipamentos
novos do legado (tombos que apareceram no dia), SEM parquet nem arquivos do
app "Equipamentos para Contratos".

Reusa a transformação do migrador base (``_extrair_e_transformar`` escopado)
e o inventário (``_gerar_inventario``), mas troca os passos que na base
inserem "cegamente" (dimensões e fornecedores) por versões **get-or-create** —
a diária não trunca as tabelas, então inserir de novo duplicaria catálogo.
"""
from __future__ import annotations

import os

import pandas as pd
from sqlalchemy import bindparam, text

from cadastros.equipamentos.migracao_equipamentos import MigracaoEquipamentos
from movimentos.migracao_movimentos import limpar_codigo

ARQUIVO_TYPES = "docs/types.csv"


def _get_or_create(conn, tabela, nomes, now) -> dict:
    """Garante os nomes em ``tabela`` e devolve {nome: id}."""
    nomes = [str(n) for n in pd.Series(list(nomes)).dropna().unique()
             if str(n).strip()]
    if not nomes:
        return {}
    mapa = dict(conn.execute(text(f"SELECT name, id FROM `{tabela}`")).all())
    faltando = [n for n in nomes if n not in mapa]
    for nome in faltando:
        conn.execute(text(
            f"INSERT INTO `{tabela}` (name, created_at, updated_at) "
            "VALUES (:name, :now, :now)"), {"name": nome, "now": now})
    if faltando:
        mapa = dict(conn.execute(text(f"SELECT name, id FROM `{tabela}`")).all())
    return {n: mapa[n] for n in nomes if n in mapa}


def _is_kit_map():
    mapa = {}
    if os.path.exists(ARQUIVO_TYPES):
        df = pd.read_csv(ARQUIVO_TYPES)
        for _, row in df.iterrows():
            if pd.notna(row.get("name")):
                mapa[str(row["name"]).strip().upper()] = int(row.get("is_kit", 0))
    return mapa


def _carregar_dimensoes(mig, df_master, now):
    with mig.engine_new.begin() as conn:
        grupos = _get_or_create(conn, "groups", df_master["grupo"], now)
        marcas = _get_or_create(conn, "brands", df_master["marca"], now)

        is_kit = _is_kit_map()
        mapa_types = dict(conn.execute(text("SELECT name, id FROM types")).all())
        for tipo in [str(t) for t in pd.Series(df_master["tipo"]).dropna().unique()
                     if str(t).strip()]:
            if tipo not in mapa_types:
                conn.execute(text(
                    "INSERT INTO types (name, is_kit, created_at, updated_at) "
                    "VALUES (:name, :is_kit, :now, :now)"),
                    {"name": tipo, "is_kit": is_kit.get(tipo.upper(), 0), "now": now})
        mapa_types = dict(conn.execute(text("SELECT name, id FROM types")).all())

        df_master["group_id"] = df_master["grupo"].map(grupos)
        df_master["brand_id"] = df_master["marca"].map(marcas)
        df_master["type_id"] = df_master["tipo"].map(mapa_types)

        # Produtos: get-or-create por (brand_id, type_id, group_id).
        base_prod = pd.read_sql(
            "SELECT id AS product_id, brand_id, type_id, group_id FROM products",
            mig.engine_new)
        chave_existente = {
            (int(r.brand_id), int(r.type_id), int(r.group_id)): int(r.product_id)
            for r in base_prod.itertuples()
            if pd.notna(r.brand_id) and pd.notna(r.type_id) and pd.notna(r.group_id)
        }
        combos = df_master[["marca", "tipo", "grupo", "brand_id", "type_id",
                            "group_id"]].drop_duplicates()
        for row in combos.itertuples():
            chave = (int(row.brand_id), int(row.type_id), int(row.group_id))
            if chave in chave_existente:
                continue
            nome = " ".join(p for p in [str(row.tipo), str(row.grupo), str(row.marca)]
                            if p and p != "nan").strip() or "PRODUTO SEM ESPECIFICAÇÃO"
            res = conn.execute(text("""
                INSERT INTO products (name, brand_id, type_id, group_id, is_asset,
                    length, width, height, weight, min_quantity, max_quantity,
                    created_at, updated_at)
                VALUES (:name, :brand_id, :type_id, :group_id, 1,
                    0, 0, 0, 0, 1, 2, :now, :now)
            """), {"name": nome, "brand_id": chave[0], "type_id": chave[1],
                   "group_id": chave[2], "now": now})
            chave_existente[chave] = int(res.lastrowid)

        base_prod = pd.read_sql(
            "SELECT id AS product_id, brand_id, type_id, group_id FROM products",
            mig.engine_new)
        db_prod = {
            (int(r.brand_id), int(r.type_id), int(r.group_id)): int(r.product_id)
            for r in base_prod.itertuples()
            if pd.notna(r.brand_id) and pd.notna(r.type_id) and pd.notna(r.group_id)
        }
        df_master["product_id"] = [
            db_prod.get((int(b), int(t), int(g)))
            for b, t, g in zip(df_master["brand_id"], df_master["type_id"],
                               df_master["group_id"])
        ]
    return df_master


def _carregar_fornecedores(mig, df_master):
    with mig.engine_new.connect() as conn:
        fornecedores = dict(conn.execute(text("SELECT name, id FROM suppliers")).all())
    mapa = {str(n).strip().lower(): i for n, i in fornecedores.items()}
    alucom = mapa.get("alucom") or mapa.get("alucom ltda")
    if alucom is None:
        raise ValueError("Fornecedor ALUCOM não encontrado em suppliers")

    def buscar(marca):
        if marca is None or not str(marca).strip():
            return alucom
        m = str(marca).strip().lower()
        if m in mapa:
            return mapa[m]
        for nome, sid in mapa.items():
            if m in nome or nome in m:
                return sid
        return alucom

    df_master["supplier_id"] = df_master["marca"].apply(buscar)
    return df_master


def _remap_id_legado(olds, existentes) -> dict:
    """Id do refatorado por equipamento do legado: mantém o id do legado quando
    livre; em colisão (id já usado por equipamento do app) usa o próximo livre.
    ``existentes`` = ids já ocupados no refatorado. Devolve {id_legado: id_novo}.
    """
    proximo = (max(existentes) + 1) if existentes else 1
    usados = set(existentes)
    remap: dict[int, int] = {}
    for old in olds:
        if old not in usados:
            remap[old] = old
            usados.add(old)
        else:
            remap[old] = proximo
            usados.add(proximo)
            proximo += 1
    return remap


def aplicar(engine_new, engine_legado, ids) -> int:
    """Cria os equipamentos do dia, casando pelo TOMBO (``number``).

    O id do refatorado NÃO é reaproveitado do legado cegamente: ids do legado
    podem colidir com equipamentos criados pelo próprio app (ex.: entrada para
    cadastro de tombos). Mantém o id do legado quando livre e, em colisão, usa
    o próximo id livre. O vínculo com o legado passa a ser o tombo. Devolve a
    quantidade inserida.
    """
    ids = sorted({int(i) for i in ids})
    if not ids:
        return 0

    mig = MigracaoEquipamentos(engine_new, engine_legado)
    with engine_legado.connect() as c:
        tombo_legado = {
            int(r[0]): limpar_codigo(r[1])
            for r in c.execute(
                text("SELECT id, numero FROM aluguel_equipamentos "
                     "WHERE id IN :ids").bindparams(bindparam("ids", expanding=True)),
                {"ids": ids}).all()
        }
    with engine_new.connect() as c:
        ids_existentes = {int(r[0]) for r in c.execute(
            text("SELECT id FROM equipments")).all()}
        tombos_existentes = {
            limpar_codigo(r[0])
            for r in c.execute(text(
                "SELECT number FROM equipments WHERE number IS NOT NULL")).all()
        }
    # Só cria equipamentos cujo TOMBO ainda não existe no refatorado.
    ids = [i for i in ids if tombo_legado.get(i)
           and tombo_legado[i] not in tombos_existentes]
    if not ids:
        return 0

    mig._garantir_coluna_tipo_legado()
    df_master = mig._extrair_e_transformar(somente_ids=ids)
    if df_master.empty:
        return 0

    # Id do refatorado: id do legado se livre; senão, próximo livre (colisão
    # com equipamento do app). O vínculo legado->refatorado é o tombo.
    id_legado_ints = df_master["id_legado"].astype(int)
    df_master["id_legado"] = id_legado_ints.map(
        _remap_id_legado(id_legado_ints.tolist(), ids_existentes))

    df_master = _carregar_dimensoes(mig, df_master, mig.now)
    mig._carregar_enderecos_e_locations()
    df_master = _carregar_fornecedores(mig, df_master)
    mig._gerar_inventario(df_master)
    return int(mig.stats.get("equipments", 0))
