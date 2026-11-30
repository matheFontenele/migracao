"""Compara a quantidade de estoque (product_items) entre o banco local e a produção.

Os dois bancos não compartilham ids de produto: o catálogo local foi reconstruído
na migração, então o de-para é feito pela chave natural (marca, tipo, grupo).

Uso:
    .venv/bin/python verificar_estoque_produtos.py [--csv CAMINHO]

Somente leitura.
"""
from __future__ import annotations

import argparse
import csv
from datetime import datetime
from pathlib import Path

from sqlalchemy import create_engine, text

LOCAL = "mysql+pymysql://root:root@127.0.0.1:3307/controle-interno"
PROD = "mysql+pymysql://root:root@127.0.0.1:3307/prod_14_11"


def carregar_produtos(engine, schema: str) -> dict[tuple, tuple[int, str]]:
    sql = f"""
        SELECT p.id, b.name, t.name, g.name, p.name
          FROM `{schema}`.products p
          LEFT JOIN `{schema}`.brands b ON b.id = p.brand_id
          LEFT JOIN `{schema}`.types  t ON t.id = p.type_id
          LEFT JOIN `{schema}`.`groups` g ON g.id = p.group_id
    """
    with engine.connect() as conn:
        rows = conn.execute(text(sql)).fetchall()

    mapa: dict[tuple, tuple[int, str]] = {}
    for pid, marca, tipo, grupo, nome in rows:
        mapa.setdefault((marca, tipo, grupo), (int(pid), nome))
    return mapa


def carregar_saldo(engine, schema: str) -> dict[int, float]:
    sql = f"SELECT product_id, SUM(quantity) FROM `{schema}`.product_items GROUP BY product_id"
    with engine.connect() as conn:
        return {int(pid): float(qtd or 0) for pid, qtd in conn.execute(text(sql))}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--csv", default=None)
    args = parser.parse_args()

    eng_local = create_engine(LOCAL, future=True)
    eng_prod = create_engine(PROD, future=True)

    produtos_local = carregar_produtos(eng_local, "controle-interno")
    produtos_prod = carregar_produtos(eng_prod, "prod_14_11")
    saldo_local = carregar_saldo(eng_local, "controle-interno")
    saldo_prod = carregar_saldo(eng_prod, "prod_14_11")

    total_local = sum(saldo_local.values())
    total_prod = sum(saldo_prod.values())

    linhas = []
    for chave, (pid_local, nome) in produtos_local.items():
        if chave not in produtos_prod:
            continue
        pid_prod, _ = produtos_prod[chave]
        qtd_local = saldo_local.get(pid_local, 0.0)
        qtd_prod = saldo_prod.get(pid_prod, 0.0)
        linhas.append(
            {
                "produto": nome,
                "marca": chave[0],
                "tipo": chave[1],
                "grupo": chave[2],
                "product_id_local": pid_local,
                "product_id_prod": pid_prod,
                "qtd_local": qtd_local,
                "qtd_prod": qtd_prod,
                "diferenca": qtd_local - qtd_prod,
            }
        )

    divergentes = [l for l in linhas if l["qtd_local"] != l["qtd_prod"]]

    sem_par_local = [
        (nome, saldo_local.get(pid, 0.0))
        for chave, (pid, nome) in produtos_local.items()
        if chave not in produtos_prod
    ]
    sem_par_prod = [
        (nome, saldo_prod.get(pid, 0.0))
        for chave, (pid, nome) in produtos_prod.items()
        if chave not in produtos_local
    ]

    print(f"Total local: {total_local:,.2f}")
    print(f"Total producao: {total_prod:,.2f}")
    print(f"Diferenca total: {total_local - total_prod:,.2f}")
    print()
    print(f"Produtos mapeados por (marca, tipo, grupo): {len(linhas)}")
    print(f"  quantidade igual: {len(linhas) - len(divergentes)}")
    print(f"  quantidade divergente: {len(divergentes)}")
    print(f"Produtos locais sem par: {len(sem_par_local)} (saldo {sum(q for _, q in sem_par_local):,.2f})")
    print(f"Produtos da producao sem par: {len(sem_par_prod)} (saldo {sum(q for _, q in sem_par_prod):,.2f})")
    print()
    print("Maiores divergencias:")
    for linha in sorted(divergentes, key=lambda l: -abs(l["diferenca"]))[:15]:
        print(
            f"  {linha['produto'][:60]:60} local={linha['qtd_local']:>12,.0f} "
            f"prod={linha['qtd_prod']:>12,.0f} dif={linha['diferenca']:>+12,.0f}"
        )

    destino = Path(args.csv) if args.csv else Path(f"estoque_divergente_{datetime.now():%Y%m%d_%H%M}.csv")
    with destino.open("w", newline="", encoding="utf-8") as fh:
        campos = list(linhas[0].keys()) if linhas else []
        escritor = csv.DictWriter(fh, fieldnames=campos)
        escritor.writeheader()
        escritor.writerows(sorted(divergentes, key=lambda l: -abs(l["diferenca"])))
    print(f"\nCSV: {destino} ({len(divergentes)} linhas)")


if __name__ == "__main__":
    main()
