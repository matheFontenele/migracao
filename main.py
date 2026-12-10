import argparse
import fcntl
import sys
import os

from sqlalchemy import text
from config.database import obter_engines

ARQUIVO_LOCK = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".migracao.lock")
_lock_handle = None


def adquirir_lock_execucao():
    """Impede duas execuções simultâneas do pipeline.

    Execuções concorrentes truncam as mesmas tabelas e uma apaga os dados que a
    outra acabou de inserir, deixando o banco com estado parcial.
    """
    global _lock_handle
    handle = open(ARQUIVO_LOCK, "a+")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.seek(0)
        pid = handle.read().strip() or "desconhecido"
        print(
            "❌ Já existe outra execução da migração em andamento "
            f"(PID {pid}, lock {ARQUIVO_LOCK}). Abortando para evitar "
            "sobrescrita concorrente dos dados."
        )
        sys.exit(2)
    handle.seek(0)
    handle.truncate()
    handle.write(str(os.getpid()))
    handle.flush()
    _lock_handle = handle

# ==============================================================================
# 1. WRAPPERS COM LAZY LOADING (Importação Tardia)
# ==============================================================================

def iniciar_reset_banco(eng_novo, eng_legado):
    """Executa o TRUNCATE apenas nas tabelas listadas no array TABELAS"""
    print("\n⚠️ ATENÇÃO: Iniciando limpeza das tabelas selecionadas no banco NOVO...")
    with eng_novo.connect() as conn:
        trans = conn.begin()
        try:
            # 1. Desliga chaves estrangeiras
            conn.execute(text("SET FOREIGN_KEY_CHECKS = 0;"))
            
            # 2. Trunca as tabelas do array
            for tabela in TABELAS:
                conn.execute(text(f"TRUNCATE TABLE `{tabela}`;"))
                print(f"  🗑️ Tabela `{tabela}` truncada.")
                
            # 3. Religa chaves estrangeiras
            conn.execute(text("SET FOREIGN_KEY_CHECKS = 1;"))
            
            trans.commit()
            print(f"\n☢️ LIMPEZA CONCLUÍDA: {len(TABELAS)} tabelas zeradas com sucesso.")
            
        except Exception as e:
            trans.rollback()
            conn.execute(text("SET FOREIGN_KEY_CHECKS = 1;"))
            raise e
        
def iniciar_reset_movimentos(eng_novo, eng_legado):
    """Executa o TRUNCATE apenas nas tabelas listadas no array TABELAS_MOVIMENTOS"""
    print("\n⚠️ ATENÇÃO: Iniciando limpeza das tabelas referentes aos movimentos no banco NOVO...")
    with eng_novo.connect() as conn:
        trans = conn.begin()
        try:
            # 1. Desliga chaves estrangeiras
            conn.execute(text("SET FOREIGN_KEY_CHECKS = 0;"))
            
            # 2. Trunca as tabelas do array
            for tabela in TABELAS_MOVIMENTOS:
                conn.execute(text(f"TRUNCATE TABLE `{tabela}`;"))
                print(f"  🗑️ Tabela `{tabela}` truncada.")
                
            # 3. Religa chaves estrangeiras
            conn.execute(text("SET FOREIGN_KEY_CHECKS = 1;"))
            
            trans.commit()
            print(f"\n☢️ LIMPEZA CONCLUÍDA: {len(TABELAS_MOVIMENTOS)} tabelas zeradas com sucesso.")
            
        except Exception as e:
            trans.rollback()
            conn.execute(text("SET FOREIGN_KEY_CHECKS = 1;"))
            raise e

def iniciar_clientes(eng_novo, eng_legado):
    from cadastros.clientes.migracao_cliente import MigracaoClientes
    migrador = MigracaoClientes(eng_novo, eng_legado)
    migrador.executar()

def iniciar_contratos(eng_novo, eng_legado, argumentos_cli=None):
    from cadastros.contratos import migracao_contratos
    migracao_contratos.executar(eng_novo, eng_legado, argumentos_cli)

def iniciar_exportar_contratos(eng_novo, eng_legado):
    from cadastros.contratos import exportar_contratos_json
    exportar_contratos_json.executar(eng_novo, eng_legado)

def iniciar_contratantes(eng_novo, eng_legado):
    from cadastros.contratos import migracao_contratantes
    migracao_contratantes.executar(eng_novo, eng_legado)

def iniciar_equipamentos(eng_novo, eng_legado):
    from cadastros.equipamentos import migracao_equipamentos
    migracao_equipamentos.executar(eng_novo, eng_legado)

def iniciar_insumos(eng_novo, eng_legado):
    from cadastros.equipamentos import migracao_insumos
    migracao_insumos.executar(eng_novo, eng_legado)

def iniciar_parquets(eng_novo, eng_legado):
    from movimentos import geracao_parquets
    geracao_parquets.executar(eng_novo)

def iniciar_aluguel(eng_novo, eng_legado):
    from movimentos import migracao_aluguel
    migracao_aluguel.executar(eng_novo, eng_legado)

def iniciar_reserva(eng_novo, eng_legado):
    from movimentos import migracao_reserva
    migracao_reserva.executar(eng_novo, eng_legado)

def iniciar_devolucao(eng_novo, eng_legado):
    from movimentos import migracao_devolucao
    migracao_devolucao.executar(eng_novo, eng_legado)
    
def iniciar_substituicao(eng_novo, eng_legado):
    from movimentos import migracao_substituicao
    migracao_substituicao.executar(eng_novo, eng_legado)

def iniciar_manutencao(eng_novo, eng_legado):
    from movimentos import migracao_manutencao
    migracao_manutencao.executar(eng_novo, eng_legado)

def iniciar_movimentos(eng_novo, eng_legado):
    from movimentos import orquestrador_movimentos
    orquestrador_movimentos.executar(eng_novo, eng_legado)

def iniciar_liberacao_estoque(eng_novo, eng_legado):
    from movimentos.migracao_movimentos import liberar_equipamentos_clientes_estoque
    liberar_equipamentos_clientes_estoque(eng_novo, eng_legado)

def iniciar_backfill_delivery_date(eng_novo, eng_legado, argumentos_cli=None):
    from backfill_shipment_delivery_date import main as executar_backfill_cli
    executar_backfill_cli(argv=argumentos_cli, engine_new=eng_novo)

def iniciar_atualizacao_datas_contrato(eng_novo, eng_legado):
    from movimentos.atualizacao_contratos_data import AtualizacaoContratosData
    # Se a classe exigir apenas engine_new, passe apenas ela.
    migrador = AtualizacaoContratosData(eng_novo)
    migrador.executar()

def iniciar_requisicoes_2026(eng_novo, eng_legado, argumentos_cli=None):
    from movimentos.migracao_requisicoes_2026 import main as executar_migracao
    executar_migracao(argv=argumentos_cli, engine_new=eng_novo,
                      engine_legado=eng_legado)

def iniciar_analise_delta_producao(eng_novo, eng_legado, argumentos_cli=None):
    from sincronizar_atualizacoes_producao import main as sincronizar_delta
    sincronizar_delta(argv=argumentos_cli, engine_new=eng_novo)

def iniciar_ajustes_movimentos(eng_novo, eng_legado, argumentos_cli=None):
    from ajustes.ajustes_movimentos import executar as executar_ajustes
    executar_ajustes(eng_novo, eng_legado, argumentos_cli)

def iniciar_atualizacao_diaria(eng_novo, eng_legado, argumentos_cli=None):
    from atualizacao.cli import main as executar_atualizacao
    return executar_atualizacao(argv=argumentos_cli, engine_new=eng_novo,
                                engine_legado=eng_legado)

# ==============================================================================
# 2. MAPEAMENTO DE TAREFAS E GRUPOS
# ==============================================================================
TABELAS = [
    'shipment_items',
    'shipment_movements',
    'shipments',
    'service_order_item_extra_equipments',
    'movement_items',
    'movements',
    'service_order_items',
    'service_orders',
    'equipments',
    'transaction_items',
    'transactions',
    'product_items',
    'products',
    'types',
    'brands',
    'groups',
    'contract_recipient_addresses',
    'contract_items',
    'contracts',
    'addresses',
    'customers',
    'suppliers',
    'equipment_history',
    'maintenance_items',
    'maintenances',
    'billing_items',
    'billings',
    'volumes',
    'volume_items',
    # Dependentes das entidades acima. Não são gerados pelos módulos de
    # migração, mas guardam FKs para ids que o reset recria; sem a limpeza
    # eles ficariam apontando para registros de outra execução.
    'locations',
    'return_confirmations_items',
    'return_confirmations',
    'romaneios',
    'shipment_document_movements',
    'shipment_documents',
    'service_order_accessories',
    'related_equipments',
    'equipment_upgrades',
    'maintenance_documents',
    'destination_orders',
    'groups_subgroups',
    'type_groups',
    # Estado da atualização diária: um reset completo invalida os watermarks e
    # o mapa de movimentos da carga anterior.
    'legacy_sync_state',
    'legacy_movement_map'
]

TABELAS_MOVIMENTOS = [
    'shipment_items',
    'shipment_movements',
    'shipments',
    'service_order_item_extra_equipments',
    'movement_items',
    'movements',
    'service_order_items',
    'service_orders',
    'equipment_history',
    'maintenance_items',
    'maintenances',
    'billing_items',
    'billings',
    'volumes',
    'volume_items',
    # Sem os movimentos, o mapa legado -> novo deixa de valer.
    'legacy_movement_map'
]

TAREFAS = {
    "reset_banco": iniciar_reset_banco,
    "clientes": iniciar_clientes,
    "contratos": iniciar_contratos,
    "exportar_contratos": iniciar_exportar_contratos,
    "contratantes": iniciar_contratantes,
    "equipamentos": iniciar_equipamentos,
    "insumos": iniciar_insumos,
    "parquets": iniciar_parquets,
    "movimentos_aluguel": iniciar_aluguel,
    "movimentos_reserva": iniciar_reserva,
    "movimentos_devolucao": iniciar_devolucao,
    "movimentos_substituicao": iniciar_substituicao,
    "movimentos_manutencao": iniciar_manutencao,
    "movimentos": iniciar_movimentos,
    "liberar_estoque": iniciar_liberacao_estoque,
    "backfill_delivery_date": iniciar_backfill_delivery_date,
    "reset_movimentos": iniciar_reset_movimentos,
    "atualizar_datas_contrato": iniciar_atualizacao_datas_contrato,
    "requisicoes": iniciar_requisicoes_2026,
    "atualizacoes_producao": iniciar_analise_delta_producao,
    "ajustes_movimentos": iniciar_ajustes_movimentos,
    "atualizacao_diaria": iniciar_atualizacao_diaria,
}

GRUPOS = {
    "cadastros": ["clientes", "contratos", "contratantes", "equipamentos", "insumos"],
    "todos": ["clientes", "contratos", "contratantes", "equipamentos", "insumos", "parquets", "movimentos", "movimentos_manutencao", "atualizar_datas_contrato", "ajustes_movimentos"]
}

def despachar_tarefa(nome_tarefa, eng_novo, eng_legado, argumentos_cli=None):
    funcao_alvo = TAREFAS[nome_tarefa]

    print(f"\n🚀 EXECUTANDO: {nome_tarefa.upper()}...")
    try:
        if nome_tarefa in {"backfill_delivery_date", "requisicoes",
                           "atualizacoes_producao", "ajustes_movimentos",
                           "contratos", "atualizacao_diaria"}:
            funcao_alvo(eng_novo, eng_legado, argumentos_cli)
        else:
            funcao_alvo(eng_novo, eng_legado)
        print(f"✅ {nome_tarefa.upper()} concluído com sucesso.")
        
    except Exception as e:
        print(f"\n❌ {nome_tarefa.upper()} ABORTOU COM ERRO CRÍTICO: {e}")
        import traceback
        traceback.print_exc()
        sys.exit(1)

# ==============================================================================
# 3. INTERFACE DE LINHA DE COMANDO (CLI)
# ==============================================================================
def main():
    parser = argparse.ArgumentParser(description="Pipeline de Migração Orquestrado")
    parser.add_argument(
        "alvo", nargs="?", default="todos",
        help="Opções: cadastros, todos OU módulos individuais (clientes, contratos, equipamentos...)"
    )
    parser.add_argument(
        "argumentos_extra",
        nargs=argparse.REMAINDER,
        help="Argumentos específicos de backfill_delivery_date, requisicoes, "
             "atualizacoes_producao, ajustes_movimentos, contratos, cadastros ou todos "
             "(--incluir-novos, --permitir-reducao, --ignorar-pendentes).",
    )

    args = parser.parse_args()
    alvo = args.alvo.lower().strip()
    if args.argumentos_extra and alvo not in {"backfill_delivery_date", "requisicoes",
                                             "atualizacoes_producao", "ajustes_movimentos",
                                             "contratos", "atualizacao_diaria",
                                             "todos", "cadastros"}:
        parser.error("argumentos extras só são aceitos com backfill_delivery_date, "
                     "requisicoes, atualizacoes_producao, ajustes_movimentos, "
                     "contratos, atualizacao_diaria, cadastros ou todos")

    adquirir_lock_execucao()

    if alvo not in TAREFAS and alvo not in GRUPOS:
        print(f"❌ Erro: Alvo '{alvo}' não reconhecido pelo sistema.\n")
        print("Comandos válidos para Lote:")
        print("  python main.py todos        (Roda a esteira inteira)")
        print("  python main.py cadastros    (Roda apenas clientes, contratos, contratantes, equipamentos, insumos)")
        print("\nComandos válidos para Debug Individual:")
        for t in TAREFAS.keys():
            print(f"  python main.py {t}")
        sys.exit(1)

    print("🔌 Orquestrador: Estabelecendo conexões com os bancos...")
    eng_novo, eng_legado = obter_engines()

    if alvo in GRUPOS:
        lista_execucao = GRUPOS[alvo]
        print(f"⚡ Disparando migração em lote: {alvo.upper()}...")
        
        for etapa in lista_execucao:
            # Em lote, os argumentos extras valem só para contratos
            # (ex.: --ignorar-pendentes), que é quem os entende.
            extras = args.argumentos_extra if etapa == "contratos" else None
            despachar_tarefa(etapa, eng_novo, eng_legado, extras)
            
        print(f"\n🏆 LOTE '{alvo.upper()}' FINALIZADO COM 100% DE INTEGRIDADE!")
        
    else:
        print(f"🐛 Modo Debug Ativado: Execução isolada.")
        despachar_tarefa(
            alvo,
            eng_novo,
            eng_legado,
            argumentos_cli=args.argumentos_extra,
        )


if __name__ == "__main__":
    main()
