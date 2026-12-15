"""CLI da atualização diária.

Uso:
    .venv/bin/python -m atualizacao.cli --inicializar
    .venv/bin/python -m atualizacao.cli --reconstruir-mapa
    .venv/bin/python -m atualizacao.cli            # relatório (dry-run)
    .venv/bin/python -m atualizacao.cli --clientes # sincroniza clientes
    .venv/bin/python -m atualizacao.cli --movimentos --aplicar
    .venv/bin/python -m atualizacao.cli --reprocessar-movimentos 563916

A fase atual é somente leitura no banco migrado (relatórios); a aplicação das
diferenças entra na etapa seguinte.
"""
from __future__ import annotations

import argparse
from datetime import date, datetime
from pathlib import Path

from config.database import obter_engine_legado_producao, obter_engines

from .aplicar import aplicar_status
from .clientes_diaria import aplicar as aplicar_clientes
from .diff import _dia_do_dump, comparar, salvar_relatorios
from .movimentos_diaria import aplicar as aplicar_movimentos
from .movimentos_diaria import aplicar_ids as aplicar_movimentos_ids
from .estado import (
    carregar_estado,
    garantir_tabelas,
    inicializar_estado,
    reconstruir_mapa_movimentos,
    validar_dump,
)


def _parser():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--inicializar", action="store_true",
                   help="marca o dump atual como já processado (watermarks)")
    p.add_argument("--forcar", action="store_true",
                   help="recria o estado mesmo se já inicializado")
    p.add_argument("--reconstruir-mapa", action="store_true",
                   help="reconstrói legacy_movement_map a partir dos details")
    p.add_argument("--saida", default=None,
                   help="pasta dos relatórios (default: ajustes/atualizacao_diaria_<TS>)")
    p.add_argument("--dia", default=None,
                   help="dia do dump (AAAA-MM-DD); default = maior updated_at do legado")
    p.add_argument("--aplicar", action="store_true",
                   help="aplica o status dos equipamentos com mudança no dia")
    p.add_argument("--legado-prod", action="store_true",
                   help="lê o legado de PRODUÇÃO (PROD_LEGADO_DB_*) em vez do "
                        "dump local; requer túnel/credencial read-only")
    p.add_argument("--movimentos", action="store_true",
                   help="aplica os movimentos/manutenções do dia (OS, movement "
                        "e carregamentos), reusando os módulos base escopados")
    p.add_argument("--clientes", action="store_true",
                   help="sincroniza os clientes-folha do legado em addresses "
                        "(cria customers só quando necessário)")
    p.add_argument("--reprocessar-movimentos", default=None, metavar="IDS",
                   help="reaplica movimentos por id legado (separados por "
                        "vírgula), sem avançar watermarks; roda --clientes antes")
    return p


def main(argv=None, engine_new=None, engine_legado=None) -> int:
    args = _parser().parse_args(argv)
    if engine_new is None or engine_legado is None:
        engine_new, engine_legado = obter_engines()
    if args.legado_prod:
        engine_legado = obter_engine_legado_producao()

    garantir_tabelas(engine_new)

    if args.inicializar:
        estado = inicializar_estado(engine_new, engine_legado, forcar=args.forcar)
        print("Estado inicializado:")
        for fonte, info in sorted(estado.items()):
            print(f"  {fonte}: id={info['ultimo_id']} "
                  f"updated_at={info['ultimo_updated_at']}")
        return 0

    if args.reconstruir_mapa:
        resumo = reconstruir_mapa_movimentos(engine_new, engine_legado)
        print("Mapa de movimentos: "
              f"{resumo['total']} pares (details={resumo['detalhes']}, "
              f"chave_natural={resumo['chave_natural']}, "
              f"ambíguos={resumo['ambiguos']})")
        return 0

    estado = carregar_estado(engine_new)
    if not estado:
        print("❌ Estado não inicializado. Rode com --inicializar "
              "(marca o dump atual como já processado).")
        return 2

    if args.clientes:
        dia = date.fromisoformat(args.dia) if args.dia else _dia_do_dump(engine_legado)
        resumo_clientes = aplicar_clientes(engine_new, engine_legado, dia)
        print(f"📇 clientes: {resumo_clientes}")
        return 0

    if args.reprocessar_movimentos:
        ids = {int(x) for x in args.reprocessar_movimentos.split(",") if x.strip()}
        dia = date.fromisoformat(args.dia) if args.dia else _dia_do_dump(engine_legado)
        # Garante o vínculo de endereço antes de reaplicar o movimento.
        aplicar_clientes(engine_new, engine_legado, dia)
        resumo = aplicar_movimentos_ids(engine_new, engine_legado, ids)
        print(f"📊 reprocessar movimentos: {resumo}")
        return 0

    if args.movimentos:
        dia = date.fromisoformat(args.dia) if args.dia else _dia_do_dump(engine_legado)
        resumo_clientes = aplicar_clientes(engine_new, engine_legado, dia)
        print(f"📇 clientes: {resumo_clientes}")
        resumo = aplicar_movimentos(engine_new, engine_legado)
        print("📊 Movimentos da diária (OS + movement + carregamentos):")
        print(f"  equipamentos novos: {len(resumo['equipamentos'])} -> "
              f"{resumo['equipamentos']} (criados: "
              f"{resumo.get('equipamentos_criados', 0)})")
        for tipo, ids in resumo["movimentos_por_tipo"].items():
            print(f"  tipo {tipo}: {len(ids)} -> {ids}")
        print(f"  manutenções: {len(resumo['manutencoes'])} -> "
              f"{resumo['manutencoes']}")
        for nome, ids in resumo["modulos"]:
            print(f"  ▶️ módulo {nome}: {len(ids)} id(s) processado(s)")
        if not resumo["modulos"]:
            print("  ⚠️ Nada a processar.")
        if args.aplicar:
            from .diff import _dia_do_dump
            from .status_diaria import aplicar as aplicar_status_diario
            dia = date.fromisoformat(args.dia) if args.dia else _dia_do_dump(engine_legado)
            pasta = Path(args.saida or (
                "ajustes/atualizacao_diaria_"
                + datetime.now().strftime("%Y%m%d_%H%M%S")))
            res = aplicar_status_diario(engine_new, engine_legado, dia, pasta)
            print(f"  status/exclusões: {res}")
        return 0

    problemas = validar_dump(engine_legado, estado)
    if problemas:
        print("❌ O dump carregado é anterior ao já processado:")
        for problema in problemas:
            print(f"   {problema}")
        print("   Carregue um dump mais novo ou, se a troca for intencional, "
              "rode --inicializar --forcar (reprocessa a partir do zero).")
        return 3

    dia = date.fromisoformat(args.dia) if args.dia else None
    resultado = comparar(engine_new, engine_legado, estado, dia=dia)
    pasta = Path(args.saida or (
        "ajustes/atualizacao_diaria_"
        + datetime.now().strftime("%Y%m%d_%H%M%S")))
    salvar_relatorios(resultado, pasta)
    resumo = resultado["resumo"]
    print(f"📊 Atualização diária (dry-run) — dia {resumo['dia']}")
    for grupo in ("clientes", "equipamentos", "manutencoes", "movimentos"):
        print(f"  {grupo}: {resumo[grupo]}")
    if args.aplicar:
        aplicado = aplicar_status(engine_new, resultado, pasta)
        print(f"  status aplicado: {aplicado['aplicados']} "
              f"(ignorados: {aplicado['ignorados']})")
        if aplicado.get("log"):
            print(f"  log: {aplicado['log']}")
    print(f"📄 Relatórios: {pasta}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())