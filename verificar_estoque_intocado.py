#!/usr/bin/env python3
"""Garante que `product_items.quantity` não é tocado pelas etapas seguintes.

Modelo adotado (2026-11-30): o saldo de insumos vem do razão do legado
(`migracao_insumos` / `ENTRADAS_SAIDAS_ALM`), que já inclui as saídas de 2026.
Requisitos, movimentos e o delta de produção NÃO podem somar nem abater esse
saldo — senão a mesma baixa é contada duas vezes quando o app processar a
requisição (o backend baixa em `InventoryCalculator::departureTransaction`).

Uso:
    # depois do delta / status (estoque consolidado)
    .venv/bin/python verificar_estoque_intocado.py --snapshot /tmp/estoque.json

    # depois das requisições 2026
    .venv/bin/python verificar_estoque_intocado.py --check /tmp/estoque.json

Sai com código 1 se qualquer saldo por linha mudar (inclusive soma/remoção de
linhas), mostrando as primeiras divergências.
"""
from __future__ import annotations

import argparse
import json
from datetime import datetime
from pathlib import Path

from sqlalchemy import create_engine, text

URL_PADRAO = "mysql+pymysql://root:root@127.0.0.1:3307/controle-interno?charset=utf8mb4"
LIMITE_DETALHE = 20


def saldo(url: str) -> dict[int, float]:
    eng = create_engine(url)
    with eng.connect() as c:
        linhas = c.execute(text("SELECT id, quantity FROM product_items")).fetchall()
    return {int(pid): float(qtd or 0) for pid, qtd in linhas}


def total(saldos: dict[int, float]) -> float:
    return round(sum(saldos.values()), 4)


def tirar_snapshot(url: str, destino: Path) -> int:
    saldos = saldo(url)
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_text(
        json.dumps(
            {
                "criado_em": datetime.now().isoformat(timespec="seconds"),
                "linhas": len(saldos),
                "total": total(saldos),
                "saldos": {str(k): v for k, v in saldos.items()},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    print(f"snapshot de estoque: {len(saldos):,} linhas, total {total(saldos):,.2f} -> {destino}")
    return 0


def conferir(url: str, origem: Path) -> int:
    dados = json.loads(origem.read_text(encoding="utf-8"))
    esperado = {int(k): float(v) for k, v in dados["saldos"].items()}
    atual = saldo(url)

    divergencias = []
    for pid in sorted(set(esperado) | set(atual)):
        antes = esperado.get(pid)
        depois = atual.get(pid)
        if antes != depois:
            divergencias.append((pid, antes, depois))

    print(
        f"estoque: snapshot {dados['criado_em']} com {dados['linhas']:,} linhas/"
        f" total {dados['total']:,.2f} | agora {len(atual):,} linhas/ total {total(atual):,.2f}"
    )
    if not divergencias:
        print("ESTOQUE INTOCADO (nenhuma linha de product_items mudou)")
        return 0

    print(f"DIVERGENCIA: {len(divergencias)} linha(s) de product_items mudaram")
    for pid, antes, depois in divergencias[:LIMITE_DETALHE]:
        print(f"  product_item {pid}: {antes} -> {depois}")
    if len(divergencias) > LIMITE_DETALHE:
        print(f"  ... mais {len(divergencias) - LIMITE_DETALHE}")
    return 1


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--url", default=URL_PADRAO)
    grupo = p.add_mutually_exclusive_group(required=True)
    grupo.add_argument("--snapshot", type=Path, help="Grava o saldo atual como baseline.")
    grupo.add_argument("--check", type=Path, help="Compara o saldo atual com o baseline.")
    args = p.parse_args()

    try:
        if args.snapshot:
            return tirar_snapshot(args.url, args.snapshot)
        return conferir(args.url, args.check)
    except FileNotFoundError:
        print(f"baseline não encontrado: {args.check} (rode --snapshot antes)", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
