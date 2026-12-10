#!/usr/bin/env python3
"""Confere a importação das requisições 2026 já gravada no banco.

Checa contagens, duplicidade de cabeçalho (mesma chave do agrupador), itens
órfãos, cabeçalhos sem item e o protocolo dos movimentos (`movements.number`).
Sai com código 1 se algo divergir.

O protocolo era a lacuna do fluxo: o INSERT das requisições grava `number`
NULL porque não passa pelo hook `MovementNumberSequence` do Laravel. Este
verificador falha se sobrar movimento sem número ou se a sequência
(`movement_number_sequences.last_number`) ficar atrás do MAX(number).

Uso:
    .venv/bin/python verificar_requisicoes_2026.py
    .venv/bin/python verificar_requisicoes_2026.py --sem-contagem-fixa
"""
from __future__ import annotations

import argparse

from sqlalchemy import create_engine, text

MARCADOR = "Migração REQUISIÇÃO 2026.csv"
# Contagens após a unificação das prefeituras (Tauá e Aquiraz com o cadastro
# raiz 903 anexado). O agrupamento usa `cliente_id`: como as secretarias de
# Aquiraz passam a ser endereços de uma raiz única, 16 grupos de cabeçalho se
# fundem (os mesmos 16 de nível 3/approved) e 5 deles deixam de gerar
# movimento. Itens não se alteram (1.074 / 1.271). A granularidade anterior
# (um customer por setor legado) é reproduzida linha a linha e dá 453/385.
#
# Em 2026-11-24 a planilha de entrada foi atualizada com lançamentos até
# 23/11 (antes ia até 12/11): +9 requisições, +18 itens, +17 movimentos e
# +108 itens de movimento. As contagens abaixo refletem essa carga.
#
# Ainda em 2026-11-24 passou a ser ignorado o cliente SECRETARIA DE SAUDE DE
# SÃO LUIS (255 linhas, todas de 23/11): -1 requisição, -7 itens, -2 movimentos
# e -82 itens de movimento. As demais unidades de São Luís continuam migrando.
# Em 2026-11-26 a planilha foi atualizada pela operação com os envios até
# 26/11 (2.711 linhas, 109 novas): +26 requisições, +62 itens, +34 movimentos
# e +51 itens de movimento em relação à carga de 24/11.
#
# Em 2026-11-27 a recarga de cadastros reconstruiu `equipments` apenas a partir
# do legado, e o delta de produção (04-12/11) não foi reaplicado: 428
# movimentos. A diferença de 1 movimento é a entrega de 05/11 do INSTITUTO ICÓ
# (linha 331 da planilha, PAT 106252, MULTIFUNCIONAL LASER MONO M320F RICOH).
# Esse equipamento só existe em `prod_14_11` (id 168487, criado em 06/11/2026);
# não há registro dele em `aluguel_legado` nem no parquet consolidado de 27/11,
# então o PAT não resolve e a linha sai na auditoria como MOVIMENTO BLOQUEADO.
# A partir do run 20261127_1625 as regras de requisição mudaram (só Req
# Separado/Parcial, movimento a partir do PAT, Parcial com equipamento
# disponível, substituição só com tombo existente). Contagens do dry-run e do
# --execute conferiram: 46/69/43/290.
#
# Em 2026-11-28 a esteira rodou com um parquet novo (MIGRACAO_20261128_1345,
# 62.726 linhas). Dois equipamentos passaram a estar disponíveis para locação
# (status 1) e duas linhas Parcial que antes ficavam de fora entraram:
#   - SECRETARIA DE SAÚDE MUNICIPIO DE TIANGUÁ / 27-11 / separador 9683:
#     PAT 98925 substituindo 67939 -> +1 movimento, +1 item de movimento;
#   - BASE CAUCAIA - ROTA LITORAL NORTE / 27-11 / separador 9683:
#     PAT 98879 passou a entrar no movimento já existente -> +1 item.
#
# Ainda em 2026-11-28 as regras de requisição passaram a tratar insumo por
# NOME (não pelo PAT) e o separador ausente cai no usuário padrão (admin):
#   - insumo abre só o item da requisição, sem movimento, inclusive nas linhas
#     Parcial sem PAT (antes eram descartadas): +39 requisições e +99 itens;
#   - 23 linhas de insumo com PAT resolvido deixaram de gerar movimento e as 12
#     linhas com separador fora do de/para (Bruno/Logística) passaram a gerar:
#     44 -> 32 movimentos e 292 -> 281 itens de movimento;
#   - departamento pelo tipo do item: 32 itens EXPEDIÇÃO / 136 ELISANGELA
#     (antes 66/3 por causa do PAT do insumo).
#
# Em 2026-11-28 (revisão do status) descobriu-se que `fulfilled_quantity` é o
# SALDO PENDENTE na aplicação (nasce igual a `quantity` e o movimento
# decrementa), não a quantidade entregue. O importador gravava o entregue,
# então a tela mostrava `quantity - fulfilled` = item atendido mesmo sem
# entrega, enquanto o cabeçalho ficava 1. Agora o item grava o saldo pendente
# e o status conta também o insumo entregue pela `Qtd Entregue` da planilha
# (insumo não abre movimento). Requisições que eram 64/6/15 passam a 30/12/43;
# só insumo com entrega total, como a 34689 (1 de 3 kits), vira parcial.
# Em 2026-12-02 a planilha de entrada foi atualizada (2.951 linhas, +240 em
# relação à carga de 28/11) e a esteira rodou com o parquet novo
# (MIGRACAO_20261202_1256, 62.714 linhas). O resultado estabilizou em
# 96/228/46/351; os status 29/16/51 somam as 96 requisições.
#
# Em 2026-12-03 a esteira rodou com um parquet mais novo
# (MIGRACAO_20261203_1126, 62.755 linhas, snapshot de 11:20). O snapshot
# passou a alocar 10 grupos que antes estavam disponíveis — 7 de BASE
# CAUCAIA - ANTONIO VIEIRA - ROTA LITORAL NORTE e 3 de DETRAN/CE. A migração
# de movimentos os recria como locação (status 2), então as linhas Parciais
# que os pediam são bloqueadas por "equipamento indisponível para locação":
# -10 movimentos, -26 itens de movimento, -13 itens e -1 requisição. O
# resultado estabilizou em 95/215/36/325; os status 31/14/50 somam as 95.
# (Os 52 itens bloqueados por indisponibilidade são 28 status 2, 21 status 11,
# 1 status 10, 1 status 3 e 1 status 6 — coerente com o snapshot + delta.)
#
# Em 2026-12-04 a esteira rodou com a planilha de requisições atualizada
# (3.017 linhas lidas, antes 2.951) e um parquet novo
# (MIGRACAO_20261204_1153, 62.757 linhas, snapshot de 11:53). O novo snapshot
# e a planilha mudaram o agrupamento e a disponibilidade: as linhas Parciais
# bloqueadas por "equipamento indisponível para locação" caíram de 52 para 26
# (21 transformadores do INSTITUTO ICÓ em status 11, 1 status 10, 3 status 2 e
# 1 status 3). O resultado estabilizou em 92/220/39/306; os status 28/18/46
# somam as 92.
#
# Em 2026-12-07 a planilha foi atualizada (3.076 linhas, +59) e a esteira rodou
# com um parquet novo (MIGRACAO_20261207_1835, 62.757 linhas). O export trouxe
# +111 linhas «ENVIADO» (fora da migração) e perdeu 35 «Parcial» e 28 em branco.
#
# Ainda em 2026-12-07 passaram a ser ignoradas as linhas com `Etiquetas` = ADI
# (estoque interno da ALUCOM, 349 linhas depois do filtro de cliente) e o
# cliente ROTA - CRATO (15 linhas, todas dentro das ADI). Sem esse filtro o
# pareamento por similaridade abria requisição no cliente errado — a 34816
# saiu em ELEIÇÕES 2024 com equipamento da SECRETARIA DE SAÚDE DE BARBALHA.
# As ADI eram 302 linhas Separado/Parcial, mas 234 delas já eram do cliente
# ignorado SECRETARIA DE SAUDE DE SÃO LUIS; sobraram 68 elegíveis a menos
# (973 -> 905). O parquet novo também bloqueou 37 linhas Parciais por
# "equipamento indisponível para locação" (eram 26 em 04/12). Resultado:
# 85/158/28/257, status 28/13/44.
#
# Em 2026-12-08 a esteira rodou do zero (reset + cadastros) e com um export
# mais novo da planilha (3.091 linhas, +15) e um parquet novo
# (MIGRACAO_20261208_1121, 62.788 linhas, +31): os filtros de cliente/ADI/rota
# seguiram iguais (234 São Luís, 349 ADI, 15 ROTA - CRATO), o Req fora subiu
# para 1.610 (ENVIADO 1.401) e os elegíveis ficaram em 898 (eram 905). A fonte
# legada é viva (novos equipamentos criados até 07/12 16:57), então os
# cadastros também cresceram: 2.839 clientes, 94.222 equipamentos, 5.010 lotes.
# Resultado: 88/171/30/258, status 27/15/46; 12 linhas de substituição válida.
#
# Ainda em 2026-12-08 a migração de clientes passou a consolidar na origem os
# cadastros repetidos do mesmo órgão (o legado mantinha um por organização:
# ALUCOM, MOREIA, IP...). Foram 37 duplicados mesclados e o banco ficou com
# 2.802 clientes (eram 2.839). As requisições 2026 NÃO mudaram: os clientes
# consolidados não têm linha elegível na planilha, então o resultado seguiu
# 88/171/30/258, status 27/15/46. Os 58 aliases de contrato que citavam o nome
# consolidado passaram a resolver por equivalência de nome (origem
# `equivalencia`/`equivalencia_de_para`, com aviso no relatório) — nenhum caiu
# em cliente diferente do esperado (conferido em `ajustes/contratos_de_para_clientes.csv`).
#
# Ainda em 2026-12-08 as 95 linhas com `Req` vazio (coluna em branco na
# planilha) passaram a entrar SÓ como requisição, sem movimento (decisão do
# usuário: registrar a demanda sem acionar estoque). Elas formam 39
# requisições novas (todas status 1) e 73 itens; nenhum movimento novo. Duas
# linhas caem em cabeçalhos que já existiam (mesmo cliente/usuário/
# organização/transporte/data): SECRETARIA MUNICIPAL DE EDUCACAO DO MUNICIPIO
# DE ICÓ 15/10 (+22 tablets, 3 -> 2) e PREFEITURA MUNICIPAL DE AQUIRAZ 07/12
# (+2 toners, segue 2). Resultado: 127/244/30/258, status 66/16/45.
#
# Ainda em 2026-12-08 o usuário EMANUEL passou a existir no destino (user
# 9689, emanuel@alucom.com). As 31 linhas elegíveis dele (25 Separado + 6
# Parcial) deixaram de cair no usuário administrativo: são 10 requisições
# próprias, antes gravadas com `user_id = 1`. Nada mais mudou — 127/244/30/258,
# status 66/16/45.
#
# No mesmo dia `Solicitado Por` = SILVIA (10 linhas elegíveis, 2 clientes)
# passou a usar o usuário SILVIAHAS (9479) em vez do admin: 2 requisições
# próprias. Totais seguem 127/244/30/258, status 66/16/45; só 3 cabeçalhos
# continuam no admin (linhas sem solicitante).
#
# Em 2026-12-09 a esteira rodou com o parquet de kits
# (MIGRACAO_20261209_1133, 62.785 linhas, 5.761 kits ATRIBUIDOS) e perdeu
# 1 movimento legítimo: a linha 569 de AQUIRAZ (PAT 99294 substituindo 69310,
# 07/12) já tinha sido entregue pelo módulo SUBSTITUIÇÃO. O legado agora traz
# `aluguel_equipamentos.data_locacao` = 08/12 08:51 para esse tombo, então a
# substituição gera o movimento de entrega (capa 563790, cliente 2065) e o
# equipamento fica status 2. Na etapa de requisições a regra "Parcial só entra
# com equipamento disponível para locação" bloqueia a linha para não duplicar
# a entrega. Resultado: 127/243/29/257, status 66/16/45.
#
# Em 2026-12-09 a carga base foi refeita a partir do dump de 07/12 (snapshot
# anterior). Nesse retrato o tombo 99294 ainda está `situacao_id=7` e sem
# `data_locacao`, então o módulo SUBSTITUIÇÃO não entrega a linha: a requisição
# 34887 (AQUIRAZ, PAT 99294 substitui 69310) entra e cria o movimento — volta
# ao 127/244/30/258, status 66/16/45. Os 243/29/257 acima valem para dumps em
# que o tombo 99294 já está entregue (08/12 em diante).
#
# Em 2026-12-10 o `docs/requisicao2026.csv` foi atualizado junto com o dump de
# 09/12 (3.358 linhas carregadas). O conjunto elegível cresceu e a carga passou
# a 141/265/35/264, status 74/17/50; solicitante ficou emanuel 11 / SILVIAHAS 1.
# As checagens de integridade (órfãos, protocolos, sequência, coerência de
# status, insumo com movimento) continuam em zero.
ESPERADO = {"requisicoes": 141, "itens": 265, "movimentos": 35, "itens_movimento": 264}
# Status pelo atendimento real: 1 = NÃO ATENDIDA (nada entregue),
# 2 = PARCIALMENTE ATENDIDA (algum item sem a quantidade pedida) e
# 3 = TOTALMENTE ATENDIDA (todo item com a quantidade entregue). Equipamento
# conta pelo movimento criado; insumo, pela `Qtd Entregue` da planilha
# (insumo não abre movimento), gravada como saldo pendente em
# `fulfilled_quantity`/`fulfilled_quantity_product`.
ESPERADO_STATUS = {1: 74, 2: 17, 3: 50}


def verificar(url: str, contagem_fixa: bool = True) -> int:
    eng = create_engine(url)
    with eng.connect() as c:
        def contar(sql: str, **extra) -> int:
            return int(c.execute(text(sql), {"m": f"%{MARCADOR}%", **extra}).scalar())

        total = {
            "requisicoes": contar(
                "SELECT COUNT(*) FROM service_orders WHERE details LIKE :m"),
            "itens": contar(
                "SELECT COUNT(*) FROM service_order_items WHERE service_order_id IN "
                "(SELECT id FROM service_orders WHERE details LIKE :m)"),
            "movimentos": contar(
                "SELECT COUNT(*) FROM movements WHERE details LIKE :m"),
            "itens_movimento": contar(
                "SELECT COUNT(*) FROM movement_items WHERE movement_id IN "
                "(SELECT id FROM movements WHERE details LIKE :m)"),
        }
        # Chave do agrupador: cliente + usuário + organização + envio + data + previsão.
        duplicados = c.execute(text("""
            SELECT COUNT(*) FROM (
                SELECT recipient_customer_id, user_id, organization_id,
                       mode_transport_id, DATE(created_at) dia, DATE(deadline) prazo,
                       COUNT(*) q
                FROM service_orders WHERE details LIKE :m
                GROUP BY recipient_customer_id, user_id, organization_id,
                         mode_transport_id, DATE(created_at), DATE(deadline)
                HAVING q > 1
            ) t
        """), {"m": f"%{MARCADOR}%"}).scalar()
        orfaos = c.execute(text("""
            SELECT COUNT(*) FROM service_order_items soi
            LEFT JOIN service_orders so ON so.id = soi.service_order_id
            WHERE soi.service_order_id IN (
                SELECT id FROM service_orders WHERE details LIKE :m)
              AND so.id IS NULL
        """), {"m": f"%{MARCADOR}%"}).scalar()
        sem_item = c.execute(text("""
            SELECT COUNT(*) FROM service_orders so
            WHERE so.details LIKE :m
              AND NOT EXISTS (SELECT 1 FROM service_order_items soi
                              WHERE soi.service_order_id = so.id)
        """), {"m": f"%{MARCADOR}%"}).scalar()

        sem_protocolo = c.execute(text(
            "SELECT COUNT(*) FROM movements WHERE details LIKE :m "
            "AND (`number` IS NULL OR `number` = '')"),
            {"m": f"%{MARCADOR}%"}).scalar_one()
        protocolos_duplicados = c.execute(text("""
            SELECT COUNT(*) FROM (
                SELECT `number` n, COUNT(*) q FROM movements
                WHERE details LIKE :m AND `number` IS NOT NULL AND `number` <> ''
                GROUP BY `number` HAVING q > 1
            ) t
        """), {"m": f"%{MARCADOR}%"}).scalar_one()
        maximo = int(c.execute(text(
            "SELECT COALESCE(MAX(CAST(`number` AS UNSIGNED)), 0) FROM `movements` "
            "WHERE `number` IS NOT NULL AND `number` <> ''")).scalar() or 0)
        sequencia = c.execute(text(
            "SELECT `last_number` FROM `movement_number_sequences` WHERE `id` = 1"
        )).scalar()
        itens_sem_departamento = c.execute(text("""
            SELECT COUNT(*) FROM service_order_items soi
            WHERE soi.service_order_id IN (
                SELECT id FROM service_orders WHERE details LIKE :m)
              AND soi.department_id IS NULL
        """), {"m": f"%{MARCADOR}%"}).scalar_one()
        por_departamento = c.execute(text("""
            SELECT d.`name`, COUNT(*) FROM service_order_items soi
            JOIN service_order_departments d ON d.`id` = soi.`department_id`
            WHERE soi.service_order_id IN (
                SELECT id FROM service_orders WHERE details LIKE :m)
            GROUP BY d.`name` ORDER BY d.`name`
        """), {"m": f"%{MARCADOR}%"}).fetchall()
        por_status = dict(c.execute(text("""
            SELECT status_id, COUNT(*) FROM service_orders
            WHERE details LIKE :m GROUP BY status_id ORDER BY status_id
        """), {"m": f"%{MARCADOR}%"}).fetchall())
        # Coerência entre status e atendimento real. Equipamento é atendido
        # pelo movimento criado; insumo não abre movimento, então o
        # atendimento é o que está em `fulfilled_quantity` (saldo pendente:
        # atendido = quantity - fulfilled_quantity).
        ATENDIDO = """
            CASE WHEN soi.product_id IS NOT NULL
                 THEN GREATEST(COALESCE(soi.quantity_product, 0)
                               - COALESCE(soi.fulfilled_quantity_product, 0), 0)
                 ELSE GREATEST(COALESCE(soi.quantity, 0)
                               - COALESCE(soi.fulfilled_quantity, 0), 0)
            END
        """
        status1_com_movimento = c.execute(text("""
            SELECT COUNT(*) FROM service_orders so
            WHERE so.details LIKE :m AND so.status_id = 1
              AND EXISTS (SELECT 1 FROM movements m WHERE m.service_order_id = so.id)
        """), {"m": f"%{MARCADOR}%"}).scalar_one()
        status2_sem_movimento = c.execute(text(f"""
            SELECT COUNT(*) FROM service_orders so
            WHERE so.details LIKE :m AND so.status_id = 2
              AND NOT EXISTS (
                  SELECT 1 FROM service_order_items soi
                  WHERE soi.service_order_id = so.id AND {ATENDIDO} > 0)
        """), {"m": f"%{MARCADOR}%"}).scalar_one()
        status3_incompleto = c.execute(text(f"""
            SELECT COUNT(*) FROM service_order_items soi
            JOIN service_orders so ON so.id = soi.service_order_id
            WHERE so.details LIKE :m AND so.status_id = 3
              AND {ATENDIDO} < COALESCE(soi.quantity, 0)
        """), {"m": f"%{MARCADOR}%"}).scalar_one()
        itens_por_status = dict(c.execute(text("""
            SELECT soi.status_id, COUNT(*) FROM service_order_items soi
            JOIN service_orders so ON so.id = soi.service_order_id
            WHERE so.details LIKE :m GROUP BY soi.status_id ORDER BY soi.status_id
        """), {"m": f"%{MARCADOR}%"}).fetchall())
        item3_incompleto = status3_incompleto
        item1_com_movimento = c.execute(text(f"""
            SELECT COUNT(*) FROM service_order_items soi
            JOIN service_orders so ON so.id = soi.service_order_id
            WHERE so.details LIKE :m AND soi.status_id = 1
              AND {ATENDIDO} > 0
        """), {"m": f"%{MARCADOR}%"}).scalar_one()
        item2_sem_movimento = c.execute(text(f"""
            SELECT COUNT(*) FROM service_order_items soi
            JOIN service_orders so ON so.id = soi.service_order_id
            WHERE so.details LIKE :m AND soi.status_id = 2
              AND {ATENDIDO} = 0
        """), {"m": f"%{MARCADOR}%"}).scalar_one()
        # Insumo nao gera movimento: o saldo ja vem do razao do legado
        # (migracao_insumos). Um movimento aqui faria o app baixar de novo o
        # estoque quando a requisicao fosse processada.
        insumo_com_movimento = c.execute(text("""
            SELECT COUNT(*) FROM service_order_items soi
            JOIN service_orders so ON so.id = soi.service_order_id
            WHERE so.details LIKE :m AND soi.product_id IS NOT NULL
              AND EXISTS (SELECT 1 FROM movement_items mi
                          WHERE mi.service_order_item_id = soi.id)
        """), {"m": f"%{MARCADOR}%"}).scalar_one()
        # Linhas com `Solicitado Por` = EMANUEL (31 elegíveis) e SILVIA (10)
        # agora apontam para os usuários do destino, não para o admin. Se o
        # usuário sumir (reset sem recriar), tudo volta ao admin.
        por_usuario = dict(c.execute(text("""
            SELECT u.username, COUNT(*) FROM service_orders so
            JOIN users u ON u.id = so.user_id
            WHERE so.details LIKE :m AND u.username IN ('emanuel', 'SILVIAHAS')
            GROUP BY u.username
        """), {"m": f"%{MARCADOR}%"}).fetchall())

    print("requisicoes:", {k: f"{v:,}" for k, v in total.items()})
    print("cabecalhos duplicados:", duplicados, "| itens orfaos:", orfaos,
          "| cabecalhos sem item:", sem_item)
    print("movimentos sem protocolo:", sem_protocolo,
          "| protocolos duplicados:", protocolos_duplicados)
    print("MAX(number):", f"{maximo:,}", "| sequence last_number:",
          f"{int(sequencia):,}" if sequencia is not None else "ausente")
    print("itens sem departamento:", itens_sem_departamento,
          "| por departamento:",
          {nome: f"{qtd:,}" for nome, qtd in por_departamento})
    print("status das requisicoes:", " | ".join(
        f"{sid} {por_status.get(sid, 0):,}" for sid in (1, 2, 3, 4, 5)))
    print("status 1 com movimento:", status1_com_movimento,
          "| status 2 sem movimento:", status2_sem_movimento,
          "| itens incompletos em status 3:", status3_incompleto)
    print("itens por status:", " | ".join(
        f"{sid} {itens_por_status.get(sid, 0):,}" for sid in (1, 2, 3)))
    print("item 1 com movimento:", item1_com_movimento,
          "| item 2 sem movimento:", item2_sem_movimento,
          "| itens 3 incompletos:", item3_incompleto)
    print("itens de insumo com movimento (deve ser 0):", insumo_com_movimento)
    print("requisicoes por solicitante mapeado:", por_usuario,
          "(esperado emanuel 11, SILVIAHAS 1)")

    divergentes = []
    if contagem_fixa:
        divergentes = [k for k, v in total.items() if v != ESPERADO[k]]
    problemas = []
    if divergentes:
        problemas.append("contagens")
    if contagem_fixa and por_status != ESPERADO_STATUS:
        problemas.append("status")
    if status1_com_movimento or status2_sem_movimento or status3_incompleto:
        problemas.append("status incoerente com movimentos")
    if item1_com_movimento or item2_sem_movimento or item3_incompleto:
        problemas.append("status do item incoerente com movimentos")
    if insumo_com_movimento:
        problemas.append("insumo com movimento (abateria estoque de novo)")
    if duplicados or orfaos or sem_item:
        problemas.append("integridade")
    if sem_protocolo:
        problemas.append("movimentos sem protocolo")
    if protocolos_duplicados:
        problemas.append("protocolos duplicados")
    if sequencia is None or int(sequencia) < maximo:
        problemas.append("sequencia atrasada")
    if itens_sem_departamento:
        problemas.append("itens sem departamento")
    if contagem_fixa and por_usuario != {"emanuel": 11, "SILVIAHAS": 1}:
        problemas.append("requisicoes por solicitante mapeado")

    if problemas:
        print("DIVERGENCIA em:", ", ".join(problemas))
        return 1
    print("REQUISICOES OK (contagens, status, integridade, protocolos e sequencia conferem)")
    return 0


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--url", default="mysql+pymysql://root:root@127.0.0.1:3307/"
                                   "controle-interno?charset=utf8mb4")
    p.add_argument("--sem-contagem-fixa", action="store_true",
                   help="Não compara com as contagens esperadas da planilha.")
    args = p.parse_args()
    return verificar(args.url, contagem_fixa=not args.sem_contagem_fixa)


if __name__ == "__main__":
    raise SystemExit(main())
