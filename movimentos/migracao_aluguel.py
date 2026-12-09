import os
import glob
import pandas as pd
from sqlalchemy import text
from datetime import datetime
from tqdm import tqdm

from movimentos.migracao_movimentos import carregar_dados_compartilhados, resetar_saldo_contract_items, descobrir_id_organizacao_destino
from movimentos.classificacao_flags import (
    AVULSO, FLAGS, KIT, KIT_SEM_PAI, REJEITAR, classe_por_flags, flag_booleana,
    resolver_kit, serie_booleana,
)
from utils.sanetizador import executar_truncate_tabelas, normalizar_para_match
from movimentos.migracao_movimentos import BaseMigracaoMovimento, selecionar_equipamento_por_tombo
from config.config import CLIENTES_ESTOQUE
from config.parquet_excecoes import normalizar_tombo, tombos_priorizados

TABELAS = [
    "service_order_item_extra_equipments", "movement_items", "movements", "service_order_items", "service_orders",
    # Tabelas derivadas dos movimentos: sem elas, cada reexecução da esteira
    # acumula volumes/envios/histórico da execução anterior (ids de movimento
    # diferentes), deixando órfãos no banco.
    "volume_items", "volumes", "shipment_items", "shipment_movements", "shipments",
    "equipment_history",
]
BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def _cliente_int(valor):
    try:
        if pd.isna(valor):
            return None
    except (TypeError, ValueError):
        pass
    try:
        return int(float(valor))
    except (TypeError, ValueError):
        return None


def escolher_cliente_aluguel(cliente_legado, cliente_parquet, clientes_estoque=None):
    """Escolhe o cliente do aluguel: legado primeiro, Parquet como fallback.

    Clientes de estoque/base nao devem ser usados como destinatario; nesse
    caso, tenta o Parquet e, se ele tambem for base, mantem o legado.
    Retorna (cliente_id ou None, origem).
    """
    estoque = set(clientes_estoque or CLIENTES_ESTOQUE)
    legado = _cliente_int(cliente_legado)
    parquet = _cliente_int(cliente_parquet)

    if legado is not None and legado not in estoque:
        return legado, "legado"
    if parquet is not None and parquet not in estoque:
        return parquet, "parquet"
    if legado is not None:
        return legado, "legado_base"
    if parquet is not None:
        return parquet, "parquet_base"
    return None, "nenhum"

def resolver_equipamento_do_parquet(
    equipamento_id_parquet, tombo, dict_por_tombo, dict_por_id_legado
):
    """Resolve o equipamento do refatorado para uma linha do Parquet.

    O tombo não é único no refatorado e a busca por tombo escolhe
    deterministicamente a menor cópia — o que amarra o aluguel à máquina
    errada quando duas máquinas compartilham o número. O Parquet traz o
    ``EQUIPAMENTO_ID`` do legado, que identifica a máquina exata: ele é
    preferido quando existe no refatorado e corresponde ao mesmo tombo.
    Caso contrário, mantém a busca por tombo.
    """
    id_parquet = _cliente_int(equipamento_id_parquet)
    if id_parquet is not None and dict_por_id_legado:
        numero = dict_por_id_legado.get(id_parquet)
        if numero is not None and str(numero).strip() == str(tombo).strip():
            return id_parquet
    return dict_por_tombo.get(tombo)


class MigracaoAluguel(BaseMigracaoMovimento):

    def __init__(self, engine_new, engine_legado, dados_compartilhados, start_counter=1, limpar_ambiente=True):
        super().__init__(engine_new, engine_legado, dados_compartilhados, start_counter, limpar_ambiente)
        self.saldos_modificados = set()
        # Relatório de exceções de kit (Fase B): uma linha por motivo.
        self.relatorio_kits = []
        # Definido no carregamento do Parquet; default conservador (arquivo antigo).
        self.novo_formato_kits = False

    def limpar_tabelas_movimento(self):
        if self.limpar_ambiente:
            print("\n🧹 [ALUGUEL] Iniciando faxina estrutural nas tabelas transacionais...")
            executar_truncate_tabelas(self.engine_new, TABELAS)  

    def calcular_saldo(self, *args, **kwargs):
        """Dummy fantasma: A matemática do saldo do Excedente ocorre na classe Pai!"""
        return 0, None, int(args[0]) if pd.notna(args[0]) else None
    
    def _atualizar_saldos_mysql(self):
        if getattr(self, 'consumir_saldos', None) is False or not self.saldos_modificados: return
        print(f"\n💾 Sincronizando {len(self.saldos_modificados)} saldos modificados com o MySQL...")
        atualizados = 0
        with self.engine_new.begin() as conn:
            for c_id in self.saldos_modificados:
                qtd_final_banco = max(0, int(self.dados["saldos_por_id"][c_id]))
                res = conn.execute(text("UPDATE contract_items SET available_quantity = :nova_qtd WHERE id = :id"), {"nova_qtd": qtd_final_banco, "id": c_id})
                if res.rowcount > 0: atualizados += 1
        print(f"  ✔️ {atualizados} itens de contrato atualizados com sucesso!")

    def _salvar_relatorio_clientes_sem_contrato(self, registros):
        colunas = [
            'ID_CLIENTE_LEGADO', 'CLIENTE', 'ID_CUSTOMER_REFATORADO',
            'MOTIVO', 'CONTRACT_ID_PARQUET', 'CONTRATO_PARQUET',
            'QTD_EQUIPAMENTOS_PULADOS', 'TOMBOS',
        ]
        linhas = []
        for info in registros.values():
            linhas.append({
                'ID_CLIENTE_LEGADO': info.get('ID_CLIENTE_LEGADO'),
                'CLIENTE': info.get('CLIENTE'),
                'ID_CUSTOMER_REFATORADO': info.get('ID_CUSTOMER_REFATORADO'),
                'MOTIVO': info.get('MOTIVO'),
                'CONTRACT_ID_PARQUET': ', '.join(sorted(info['CONTRACT_ID_PARQUET'])),
                'CONTRATO_PARQUET': ' | '.join(sorted(info['CONTRATO_PARQUET'])),
                'QTD_EQUIPAMENTOS_PULADOS': len(info['TOMBOS']),
                'TOMBOS': ', '.join(sorted(info['TOMBOS'])),
            })

        df_relatorio = pd.DataFrame(linhas, columns=colunas)
        pasta_ajustes = os.path.join(os.path.dirname(BASE_DIR), 'ajustes')
        os.makedirs(pasta_ajustes, exist_ok=True)
        caminho = os.path.join(pasta_ajustes, 'clientes_sem_contrato.xlsx')
        df_relatorio.to_excel(caminho, index=False)
        print(
            f"📄 Relatório de clientes/movimentos sem contrato salvo em "
            f"'{caminho}' ({len(df_relatorio)} registros agrupados)."
        )

    def _salvar_relatorio_kits(self):
        """Relatório de exceções de kit (Fase B): contagem por motivo + tombos.

        Motivos: SEM_CONTRATO, KIT_SEM_PAI, ITEM_FORA_DO_CONTRATO, TIPO_NAO_KIT.
        Essas linhas não viraram kit e seguem como avulso.
        """
        colunas = [
            'MOTIVO', 'TOMBO', 'EQUIPAMENTO_ID', 'CONTRACT_ID',
            'CONTRACT_ITEM_ID', 'KIT_PARENT_CONTRACT_ITEM_ID', 'KIT_TYPE_ID',
        ]
        pasta_ajustes = os.path.join(os.path.dirname(BASE_DIR), 'ajustes')
        os.makedirs(pasta_ajustes, exist_ok=True)
        caminho = os.path.join(pasta_ajustes, 'relatorio_kits.csv')
        df_relatorio = pd.DataFrame(self.relatorio_kits, columns=colunas)
        df_relatorio.to_csv(caminho, index=False, encoding='utf-8-sig')

        total = len(df_relatorio)
        if total:
            print(f"🧩 Relatório de exceções de kit: {total} linha(s) não atribuída(s).")
            contagem = df_relatorio['MOTIVO'].value_counts().to_dict()
            for motivo, qtd in sorted(contagem.items()):
                print(f"    - {motivo}: {qtd}")
            tombos = sorted({str(t) for t in df_relatorio['TOMBO'].dropna()})
            print(f"    tombos afetados: {len(tombos)}"
                  + (f" ({', '.join(tombos[:20])}{'...' if len(tombos) > 20 else ''})"
                     if tombos else ""))
        else:
            print("🧩 Relatório de exceções de kit: nenhuma linha não atribuída.")
        print(f"   📄 Relatório salvo em '{caminho}'")

    def _resolver_item_parquet(self, item_id_csv, alias_item, description_item, legacy_client_id, contract_id):
        """Valida o ID do Parquet e, se necessário, resolve o item pelo alias."""
        if item_id_csv is not None:
            item_id = int(item_id_csv)
            item_info = self.dados.get('dict_item_por_id', {}).get(item_id)
            contract_id_do_item = item_info.get('contract_id') if item_info else None
            if contract_id_do_item == contract_id:
                return item_id, False

        alias_normalizado = normalizar_para_match(alias_item)
        if not alias_normalizado or contract_id is None:
            return None, item_id_csv is not None

        descricao_normalizada = normalizar_para_match(description_item)
        candidatos_exatos = [
            item_id
            for item_id, info in self.dados.get('dict_item_por_id', {}).items()
            if info['contract_id'] == int(contract_id)
            and normalizar_para_match(info.get('alias')) == alias_normalizado
            and normalizar_para_match(info.get('description')) == descricao_normalizada
        ]
        if len(candidatos_exatos) == 1:
            item_resolvido = candidatos_exatos[0]
            return item_resolvido, item_resolvido != item_id_csv

        # A consulta compartilhada vem ordenada pelos itens mais recentes;
        # setdefault mantém o primeiro item quando o alias se repete em aditivos.
        if not hasattr(self, '_indice_item_por_contrato_alias'):
            indice_cliente = {}
            indice_contrato = {}
            for chave, info in self.dados.get('dict_contrato_item_aluguel_por_chave', {}).items():
                legacy_id_item, contrato_id_item, alias_norm, _ = chave
                indice_cliente.setdefault(
                    (int(legacy_id_item), int(contrato_id_item), alias_norm),
                    int(info['id']),
                )
                indice_contrato.setdefault(
                    (int(contrato_id_item), alias_norm),
                    int(info['id']),
                )
            self._indice_item_por_contrato_alias = (indice_cliente, indice_contrato)

        indice_cliente, indice_contrato = self._indice_item_por_contrato_alias
        item_resolvido = indice_cliente.get(
            (int(legacy_client_id), int(contract_id), alias_normalizado)
        ) or indice_contrato.get((int(contract_id), alias_normalizado))
        return item_resolvido, item_resolvido is not None and item_resolvido != item_id_csv
    
    # ==============================================================================
    # MÉTODO CUSTOMIZADO: BUSCA DE MOVIMENTOS COM FILTRO DE TOMBOS (PARQUET)
    # ==============================================================================
    def _carregar_equipamentos_por_id(self, df_csv):
        """{id do equipamento no refatorado: number} para os EQUIPAMENTO_ID do Parquet.

        Só entram ids que existem no refatorado; a checagem do tombo é feita em
        ``resolver_equipamento_do_parquet``.
        """
        if 'EQUIPAMENTO_ID' not in df_csv.columns:
            return {}
        ids = pd.to_numeric(df_csv['EQUIPAMENTO_ID'], errors='coerce').dropna()
        ids = sorted({int(valor) for valor in ids})
        if not ids:
            return {}

        placeholders = ", ".join(f":id{i}" for i in range(len(ids)))
        params = {f"id{i}": valor for i, valor in enumerate(ids)}
        with self.engine_new.connect() as conn:
            linhas = conn.execute(
                text(
                    "SELECT id, number FROM equipments "
                    f"WHERE deleted_at IS NULL AND id IN ({placeholders})"
                ),
                params,
            ).fetchall()
        return {int(linha[0]): linha[1] for linha in linhas}

    def _ignorados_entrega_substituicao(self, tombos_list):
        """Tombos cujo ÚLTIMO movimento é a entrega de uma substituição.

        Nesses casos o aluguel vigente é responsabilidade do módulo de
        SUBSTITUIÇÃO (FASE 3). Se o ALUGUEL criasse a capa anterior, o
        histórico do equipamento mostraria a locação antiga como se fosse a
        vigente (ex.: tombo 48704 -> 562532 DR BRASIL, quando a última ação
        real é o envio 563427 para CEDRO).

        O critério é o mesmo "último movimento" do módulo: entre os tipos
        (1, 2, 5), o mais recente por data/id — TR (6) não conta.
        """
        if not tombos_list:
            return pd.DataFrame()

        tombos_formatados = ",".join(f"'{str(t).strip()}'" for t in tombos_list)
        query = f"""
            SELECT
                eq.id     AS equipamento_legado_id,
                eq.numero AS tombo,
                m_u.id    AS movimento_id,
                m_u.tipo  AS tipo,
                m_u.tipo_id AS tipo_id,
                m_u.data  AS data_movimento,
                m_u.cliente_id AS cliente_id
            FROM aluguel_equipamentos eq
            INNER JOIN aluguel_movimento_itens mi_u ON mi_u.equipamento_id = eq.id
            INNER JOIN aluguel_movimento m_u       ON m_u.id = mi_u.movimento_id
            WHERE eq.deleted_at IS NULL
              AND eq.situacao_id = 1
              AND eq.numero IN ({tombos_formatados})
              AND mi_u.deleted_at IS NULL
              AND m_u.deleted_at IS NULL
              AND m_u.tipo_id IN (1, 2, 5)
              -- É a entrega (lado novo) de um ciclo de substituição...
              AND EXISTS (
                  SELECT 1 FROM aluguel_substituicao sub_u
                  WHERE sub_u.substituicao_devolucao_id = m_u.id
              )
              -- ...e não existe movimento posterior no equipamento.
              AND NOT EXISTS (
                  SELECT 1
                  FROM aluguel_movimento_itens mi_n
                  INNER JOIN aluguel_movimento m_n ON m_n.id = mi_n.movimento_id
                  WHERE mi_n.equipamento_id = eq.id
                    AND mi_n.deleted_at IS NULL
                    AND m_n.deleted_at IS NULL
                    AND m_n.tipo_id IN (1, 2, 5)
                    AND (m_n.data > m_u.data
                         OR (m_n.data = m_u.data AND m_n.id > m_u.id))
              )
        """
        with self.engine_legado.connect() as conn:
            df = pd.read_sql(text(query), conn)

        if df.empty:
            return df

        # Um tombo pode ter mais de um cadastro de equipamento no legado:
        # mantém a mesma escolha determinística do restante do módulo.
        df = (
            df.sort_values(["tombo", "equipamento_legado_id"])
            .drop_duplicates(subset=["tombo"], keep="first")
            .reset_index(drop=True)
        )

        # O ALUGUEL só pode abrir mão do equipamento se o módulo SUBSTITUIÇÃO
        # realmente for gravar a entrega. `deve_processar_envio` exige o tombo
        # no CTE de último movimento tipo 5; além disso, o ciclo é descartado
        # quando o cliente do movimento não tem de/para no refatorado e o envio
        # não roda se o equipamento não existe no destino. Sem esta checagem,
        # 12 tombos (clientes base, ex.: 10662 ALUCOM SANTOS DUMONT) ficariam
        # sem NENHUM movimento depois que o aluguel deixasse de criá-los.
        entregas_subst = self.buscar_ultimo_movimento_cte(
            list(df["tombo"].astype(str).str.strip().unique()),
            tipos_permitidos=(5,),
            situacoes_permitidas=(1, 15),
        )
        mapa_clientes = self.dados.get("dict_cliente_adress", {}) or {}
        ids_ref = self.dados.get("ids_equipamentos_ref", set()) or set()

        def substituicao_vai_migrar(linha):
            tombo = str(linha["tombo"]).strip()
            if tombo not in entregas_subst:
                return False
            cliente = linha["cliente_id"]
            try:
                cliente = int(cliente)
            except (TypeError, ValueError):
                return False
            if cliente not in mapa_clientes:
                return False
            return int(linha["equipamento_legado_id"]) in ids_ref

        antes = len(df)
        df = df[df.apply(substituicao_vai_migrar, axis=1)].reset_index(drop=True)
        if len(df) != antes:
            print(
                f"ℹ️ {antes - len(df)} tombo(s) mantidos no ALUGUEL: a "
                f"SUBSTITUIÇÃO não migraria a entrega (cliente sem de/para "
                f"ou equipamento ausente no refatorado)."
            )
        if df.empty:
            return df

        df["motivo"] = (
            "Último movimento é entrega de substituição "
            "(migrado pelo módulo SUBSTITUIÇÃO)"
        )
        pasta_ajustes = os.path.join(os.path.dirname(BASE_DIR), "ajustes")
        os.makedirs(pasta_ajustes, exist_ok=True)
        caminho = os.path.join(pasta_ajustes, "aluguel_ignorados_substituicao.csv")
        df.to_csv(caminho, index=False, encoding="utf-8")
        print(
            f"⏭️ {len(df)} tombos ignorados no ALUGUEL: o último movimento é "
            f"entrega de substituição (quem migra é o módulo SUBSTITUIÇÃO)."
        )
        print(f"   📄 Relatório: {caminho}")
        return df

    def _buscar_ultimos_movimentos_aluguel(self, tombos_list):
        if not tombos_list: return {}

        ignorados = self._ignorados_entrega_substituicao(tombos_list)
        self.tombos_ignorados_substituicao = (
            set(ignorados["tombo"].astype(str).str.strip())
            if not ignorados.empty else set()
        )
        if self.tombos_ignorados_substituicao:
            tombos_list = [
                t for t in tombos_list
                if str(t).strip() not in self.tombos_ignorados_substituicao
            ]
        if not tombos_list:
            return {}

        print(f"🔍 Buscando últimos movimentos no legado cruzando com {len(tombos_list)} tombos do Parquet...")
        
        # Formata a lista para '1234', '5678', etc. para o clause IN do SQL
        tombos_formatados = ",".join(f"'{str(t).strip()}'" for t in tombos_list)
        
        query = f"""
            SELECT
                eq.id AS equipamento_id,
                eq.numero AS tombo,
                eq.nome AS nome_equipamento,
                eq.tipo_id AS eq_tipo_id,

                mov.id AS id,
                movi.id AS legacy_movement_item_id,
                mov.data AS data_movimento,
                mov.updated_at,
                mov.deleted_at,
                mov.cliente_id,
                movi.novo_orgao_id AS orgao_id,
                mov.usuario_id,
                mov.tipo_id AS tipo_id,
                mov.tipo AS tipo_movimento
            FROM aluguel_equipamentos eq
            INNER JOIN aluguel_movimento_itens movi ON movi.equipamento_id = eq.id
            INNER JOIN aluguel_movimento mov       ON mov.id = movi.movimento_id
            WHERE mov.deleted_at IS NULL
            AND movi.deleted_at IS NULL
            AND eq.deleted_at IS NULL
            AND eq.situacao_id = 1
            -- Tipo 5 (SA) também representa aluguel vigente quando a capa não
            -- faz parte de um ciclo de substituição: os lotes de 2025-10-17
            -- recriaram capas SA com o cliente corrigido e o último movimento
            -- desses equipamentos deixou de ser 1/2. As capas SA que SÃO o
            -- lado entregue de um ciclo ficam de fora — quem as migra é o
            -- módulo de substituição (evita movements.number duplicado).
            AND mov.tipo_id IN (1, 2, 5)
            AND NOT EXISTS (
                SELECT 1
                FROM aluguel_substituicao sub
                WHERE sub.substituicao_devolucao_id = mov.id
            )
            AND eq.numero IN ({tombos_formatados})
            AND mov.id = COALESCE(
                    -- 🆕 substitui o ROW_NUMBER() ... rn = 1:
                    -- último movimento ELEGÍVEL do equipamento (por data, desempate por id).
                    -- Os mesmos filtros da query externa precisam valer aqui: se o
                    -- último movimento for uma capa de substituição, antes ele era
                    -- escolhido e depois descartado pelo NOT EXISTS externo, deixando
                    -- o tombo sem candidato e sem aluguel (ex.: tombo 48704).
                    -- Preferência por A (1) e SA (5): devolução (2) não é aluguel.
                    -- Sem A/SA elegível, mantém o comportamento antigo (D).
                    (SELECT mov_x.id
                    FROM aluguel_movimento_itens movi_x
                    INNER JOIN aluguel_movimento mov_x ON mov_x.id = movi_x.movimento_id
                    WHERE movi_x.equipamento_id = eq.id
                    AND mov_x.deleted_at IS NULL
                    AND movi_x.deleted_at IS NULL
                    AND mov_x.tipo_id IN (1, 5)
                    AND NOT EXISTS (
                        SELECT 1
                        FROM aluguel_substituicao sub_x
                        WHERE sub_x.substituicao_devolucao_id = mov_x.id
                    )
                    ORDER BY mov_x.data DESC, mov_x.id DESC
                    LIMIT 1),
                    (SELECT mov_x.id
                    FROM aluguel_movimento_itens movi_x
                    INNER JOIN aluguel_movimento mov_x ON mov_x.id = movi_x.movimento_id
                    WHERE movi_x.equipamento_id = eq.id
                    AND mov_x.deleted_at IS NULL
                    AND movi_x.deleted_at IS NULL
                    AND mov_x.tipo_id = 2
                    AND NOT EXISTS (
                        SELECT 1
                        FROM aluguel_substituicao sub_x
                        WHERE sub_x.substituicao_devolucao_id = mov_x.id
                    )
                    ORDER BY mov_x.data DESC, mov_x.id DESC
                    LIMIT 1)
            )
        """
        
        with self.engine_legado.connect() as conn:
            df_movs = pd.read_sql(text(query), conn)
            
        candidatos = {}
        for _, row in df_movs.iterrows():
            candidatos.setdefault(str(row['tombo']).strip(), []).append(row)
        dict_retorno = {
            tombo: {'movimento': selecionar_equipamento_por_tombo(rows).to_dict()}
            for tombo, rows in candidatos.items()
        }
        return dict_retorno

    # ==============================================================================
    # ORQUESTRAÇÃO
    # ==============================================================================
    def executar(self):
        print("\n" + "-" * 70)
        print("📦 MÓDULO: ALUGUEL (Fonte: CSV Parquet)")
        print("-" * 70)

        arquivos_parquet = glob.glob(os.path.join("./docs/parquets", "*.parquet"))
        if not arquivos_parquet:
            raise RuntimeError(
                "Nenhum arquivo .parquet encontrado em ./docs/parquets. "
                "A migração de ALUGUEL foi abortada ANTES de limpar as tabelas."
            )

        self.limpar_tabelas_movimento()
        
        # `is_kit` vem da tabela `types` do refatorado. O docs/types.csv é de
        # outro catálogo: 173 dos 174 ids têm nomes diferentes dos tipos do
        # banco e 32 tipos apareciam como kit sem serem (ex.: id 48 =
        # FRAGMENTADORA DE PAPEL no CSV, mas MULTIFUNCIONAL LASER MONO no
        # banco). Isso prendia impressoras, thinkcentres e transformadores no
        # primeiro item do contrato (o "NOTEBOOK TIPO I").
        try:
            with self.engine_new.connect() as conn:
                self.dict_is_kit = {
                    int(tipo_id): int(is_kit)
                    for tipo_id, is_kit in conn.execute(
                        text("SELECT id, is_kit FROM types WHERE deleted_at IS NULL")
                    )
                }
            print(f"📖 Mapeamento de Tipos/Kits lido do banco: {len(self.dict_is_kit)} tipos.")
        except Exception as erro:
            print(f"⚠️ Não foi possível ler types.is_kit ({erro}). Todos assumirão is_kit = 0.")
            self.dict_is_kit = {}

        print(f"📖 Lendo dados de {len(arquivos_parquet)} arquivos Parquet...")
        df_csv = pd.concat([pd.read_parquet(arq).rename(columns=str.upper) for arq in arquivos_parquet], ignore_index=True)
        df_csv['TOMBO'] = pd.to_numeric(df_csv['TOMBO'], errors='coerce')
        df_csv = df_csv.dropna(subset=['TOMBO'])
        df_csv['TOMBO'] = df_csv['TOMBO'].astype(int).astype(str)
        df_csv['CLIENTE_ID'] = df_csv['CLIENTE_ID'].astype(str).str.replace('.0', '', regex=False)
        if 'ITEM_DO_CONTRATO' in df_csv.columns:
            df_csv['ITEM_DO_CONTRATO'] = df_csv['ITEM_DO_CONTRATO'].astype(str).str.strip().str.replace(r'\.0$', '', regex=True)
            df_csv = df_csv[df_csv['ITEM_DO_CONTRATO'].str.lower() != 'nan']
        df_csv['CONTRACT_ID'] = df_csv['CONTRACT_ID'].astype(str).str.replace('.0', '', regex=False)

        # Flags do gerador: boolean anulável (True = marcado, False = desmarcado,
        # None/ausente = nunca classificado). Sem fillna: o nulo tem significado.
        for coluna_flag in FLAGS:
            if coluna_flag in df_csv.columns:
                df_csv[coluna_flag] = serie_booleana(df_csv[coluna_flag])
            else:
                df_csv[coluna_flag] = pd.Series(pd.NA, index=df_csv.index, dtype="boolean")

        # Fase B: as colunas novas de kit só existem nos Parquets gerados pelo
        # painel atualizado. Arquivo antigo (sem elas) cai na heurística legada.
        self.novo_formato_kits = (
            "KIT_STATUS" in df_csv.columns
            or "KIT_PARENT_CONTRACT_ITEM_ID" in df_csv.columns
        )
        if self.novo_formato_kits:
            print("   🧩 Parquet com colunas de kit (Fase B) detectado.")
        
        # 🔓 Exceções ao Parquet: tombos priorizados no legado não geram aluguel
        # a partir do Parquet (o legado é quem manda para esses equipamentos).
        excecoes = tombos_priorizados(self.engine_legado)
        if excecoes:
            ignorar = df_csv['TOMBO'].apply(normalizar_tombo).isin(excecoes)
            if ignorar.any():
                print(
                    f"🔓 {int(ignorar.sum())} linha(s) do Parquet ignorada(s) por "
                    f"priorização do legado: {', '.join(sorted(excecoes))}"
                )
                df_csv = df_csv[~ignorar]
        
        tombos = df_csv['TOMBO'].unique().tolist()
        
        # 👇 INJEÇÃO DO NOVO MÉTODO SQL AQUI
        dict_ultimo_mov = self._buscar_ultimos_movimentos_aluguel(tombos)
        dict_equipamentos_novo = self.buscar_equipamentos_novo_por_tombo(tombos)
        # O tombo se repete no refatorado; o Parquet traz o EQUIPAMENTO_ID do
        # legado, que identifica a máquina exata. Validado contra o refatorado
        # (existe e o `number` é o mesmo tombo) antes de ser usado.
        dict_equip_por_id_legado = self._carregar_equipamentos_por_id(df_csv)

        with self.engine_new.connect() as conn:
            dict_contract_org = dict(zip(*pd.read_sql("SELECT id, organization_id FROM contracts", conn).values.T))
            dict_customer_org = dict(zip(*pd.read_sql("SELECT id, organization_id FROM customers", conn).values.T))
            dict_equip_org = dict(zip(*pd.read_sql("SELECT id, current_organization_id FROM equipments", conn).values.T))

        log_nao_match = []
        rejeicoes = []
        rejeitados = 0
        clientes_sem_contrato = {}

        # Vínculos reais disponíveis no banco refatorado. Isso evita inserir
        # contract_id vindo do Parquet quando esse ID não existe no destino.
        with self.engine_new.connect() as conn:
            df_contracts = pd.read_sql(
                "SELECT id AS contract_id, customer_id FROM contracts", conn
            )
        contratos_validos = set(df_contracts['contract_id'].astype(int))

        def registrar_cliente_sem_contrato(row, cli_legado_id, recipient_id, motivo):
            chave = (cli_legado_id, motivo)
            info = clientes_sem_contrato.setdefault(chave, {
                'ID_CLIENTE_LEGADO': cli_legado_id,
                'CLIENTE': row_csv_name(row, cli_legado_id),
                'ID_CUSTOMER_REFATORADO': recipient_id,
                'MOTIVO': motivo,
                'CONTRACT_ID_PARQUET': set(),
                'CONTRATO_PARQUET': set(),
                'TOMBOS': set(),
            })
            raw_contract_id = row.get('CONTRACT_ID')
            contract_id_num = pd.to_numeric(raw_contract_id, errors='coerce')
            if pd.notna(contract_id_num):
                info['CONTRACT_ID_PARQUET'].add(str(int(contract_id_num)))
            contract_name = row.get('CONTRATO')
            if pd.notna(contract_name) and str(contract_name).strip():
                info['CONTRATO_PARQUET'].add(str(contract_name).strip())
            info['TOMBOS'].add(str(row.get('TOMBO', '')).strip())

        def row_csv_name(row, cli_legado_id):
            nome = row.get('CLIENTE_NOME')
            return str(nome).strip() if pd.notna(nome) else f'ID legado {cli_legado_id}'
        
        for _, row_csv in tqdm(df_csv.iterrows(), total=df_csv.shape[0], desc="Processando ALUGUEL"):

            tombo = str(row_csv['TOMBO']).strip()
            ultimo_mov = dict_ultimo_mov.get(tombo)

            # O SQL já garante que se veio algo, é tipo 1 ou 2, com situação 1, e não deletado!
            if not ultimo_mov:
                if tombo not in getattr(self, "tombos_ignorados_substituicao", set()):
                    rejeitados += 1
                continue

            row_mov = ultimo_mov['movimento']
            
            cli_legado_id, _origem_cliente = escolher_cliente_aluguel(
                row_mov.get('cliente_id'), row_csv.get('CLIENTE_ID')
            )
            if cli_legado_id is None:
                rejeitados += 1
                continue
            
            recipient_id = self.dados["dict_cliente_adress"].get(cli_legado_id)
            equipment_id_ref = resolver_equipamento_do_parquet(
                row_csv.get('EQUIPAMENTO_ID'),
                tombo,
                dict_equipamentos_novo,
                dict_equip_por_id_legado,
            )
            
            if not recipient_id or not equipment_id_ref: 
                rejeitados += 1
                continue

            # Cliente sem contrato não é motivo para descartar: o Parquet pode
            # representar aluguel avulso. Quando CONTRACT_ID é nulo, a regra
            # abaixo classifica o movimento como AVULSO (tipo 7).

            # ==================================================================
            # 1. CLASSIFICAÇÃO PELAS FLAGS DO PARQUET (precedência sobre a heurística)
            # ==================================================================
            raw_contract_id = row_csv.get('CONTRACT_ID')
            csv_contract_id = int(float(raw_contract_id)) if pd.notna(raw_contract_id) and str(raw_contract_id).strip() not in ['None', 'nan', ''] else None

            raw_item_id = row_csv.get('CONTRACT_ITEM_ID')
            csv_item_id = int(float(raw_item_id)) if pd.notna(raw_item_id) and str(raw_item_id).strip() not in ['None', 'nan', ''] else None
            item_id_original = csv_item_id

            # Fase B: atribuição de kit do painel (colunas novas).
            kit_parent_id = _cliente_int(row_csv.get('KIT_PARENT_CONTRACT_ITEM_ID'))
            kit_type_id = _cliente_int(row_csv.get('KIT_TYPE_ID'))

            decisao = classe_por_flags(
                row_csv.get('IS_EXTRA_KIT'),
                row_csv.get('IS_AVULSO'),
                csv_contract_id,
                csv_item_id,
                kit_parent_item_id=kit_parent_id,
                novo_formato=self.novo_formato_kits,
            )
            classe_forcada = decisao[0] if decisao else None
            origem_classificacao = decisao[2] if decisao else None
            flag_kit_log = flag_booleana(row_csv.get('IS_EXTRA_KIT'))
            flag_avulso_log = flag_booleana(row_csv.get('IS_AVULSO'))

            # Resolve/valida o kit: o hospedeiro tem de pertencer ao contrato e o
            # tipo do kit tem de ser is_kit=1. Falha → avulso + relatório.
            kit_host = None
            kit_tipo = None
            materializar_kit = False
            if self.novo_formato_kits and classe_forcada in (KIT, KIT_SEM_PAI):
                kit_host, kit_tipo, exc_kit = resolver_kit(
                    classe_forcada,
                    csv_contract_id,
                    csv_item_id,
                    kit_parent_id,
                    kit_type_id,
                    item_contrato_por_id=self.dados.get("dict_item_por_id"),
                    tipo_e_kit=lambda t: self.dict_is_kit.get(t, 0) == 1,
                )
                if exc_kit is not None:
                    self.relatorio_kits.append({
                        "MOTIVO": exc_kit,
                        "TOMBO": tombo,
                        "EQUIPAMENTO_ID": row_csv.get('EQUIPAMENTO_ID'),
                        "CONTRACT_ID": csv_contract_id,
                        "CONTRACT_ITEM_ID": csv_item_id,
                        "KIT_PARENT_CONTRACT_ITEM_ID": kit_parent_id,
                        "KIT_TYPE_ID": kit_type_id,
                    })
                    # Kit não atribuível vira avulso (nunca barra o arquivo).
                    classe_forcada = KIT_SEM_PAI
                else:
                    materializar_kit = True

            if classe_forcada == REJEITAR:
                # Só existem dois conflitos sem interpretação defensável; o
                # arquivo deveria ter sido barrado em geracao_parquets.py.
                rejeicoes.append({
                    "TOMBO": tombo,
                    "EQUIPAMENTO_ID": row_csv.get('EQUIPAMENTO_ID'),
                    "CONTRACT_ID": csv_contract_id,
                    "CONTRACT_ITEM_ID": csv_item_id,
                    "IS_EXTRA_KIT": flag_kit_log,
                    "IS_AVULSO": flag_avulso_log,
                    "MOTIVO": decisao[1],
                })
                log_nao_match.append({
                    "TOMBO": tombo, "EQUIPAMENTO_CSV": row_csv.get('EQUIPAMENTO_NOME', 'NÃO INFORMADO'),
                    "ID_CLIENTE_LEGADO": cli_legado_id, "ID_CLIENTE_NOVO": recipient_id,
                    "CONTRACT_ID_CSV": csv_contract_id if csv_contract_id else "VAZIO",
                    "CONTRATO_RESOLVIDO": "REJEITADO",
                    "ITEM_CSV": row_csv.get('ITEM_DO_CONTRATO', 'VAZIO'),
                    "DESC_ITEM_CSV": row_csv.get('DESCRICAO_ITEM', 'VAZIO'),
                    "ITEM_RESOLVIDO_ID": csv_item_id if csv_item_id else "NENHUM",
                    "STATUS_FINAL": "REJEITADO",
                    "MOTIVO_EXATO": decisao[1],
                    "IS_EXTRA_KIT": flag_kit_log,
                    "IS_AVULSO": flag_avulso_log,
                    "ORIGEM_CLASSIFICACAO": "FLAG",
                })
                continue

            # Contrato inexistente no destino invalida a linha — exceto quando a
            # flag IS_AVULSO manda ignorar contrato/item.
            if classe_forcada != AVULSO and csv_contract_id is not None and csv_contract_id not in contratos_validos:
                registrar_cliente_sem_contrato(
                    row_csv, cli_legado_id, recipient_id,
                    'CONTRACT_ID_DO_PARQUET_AUSENTE_NO_REFATORADO',
                )
                rejeitados += 1
                continue

            # Remapeamento por alias só vale para Normal/Excedente (linha sem
            # classe forçada). Kit usa o primeiro item e Extra usa a cascata.
            item_remapeado = False
            if classe_forcada is None:
                csv_item_id, item_remapeado = self._resolver_item_parquet(
                    csv_item_id,
                    row_csv.get('ITEM_DO_CONTRATO'),
                    row_csv.get('DESCRICAO_ITEM'),
                    cli_legado_id,
                    csv_contract_id,
                )

            (contrato_id_res, item_id_res, is_avulso, is_kit, is_excedente, teve_match_perfeito, motivo_divergencia) = self.regras_item_contratos(
                csv_contract_id,
                kit_host if materializar_kit else csv_item_id,
                equipment_id_ref, recipient_id, self.dict_is_kit,
                abater_saldo=True, classe_forcada=classe_forcada,
            )
            if decisao is not None and decisao[2] in ("FLAG_AVULSO", "FLAG_KIT"):
                motivo_divergencia = decisao[1]

            if origem_classificacao is None:
                if is_avulso:
                    origem_classificacao = "SEM_CONTRATO"
                elif is_kit:
                    origem_classificacao = "HEURISTICA_TYPES"
                elif not teve_match_perfeito:
                    origem_classificacao = "FALLBACK"
                else:
                    origem_classificacao = "MATCH"

            # Logs de Auditoria
            if motivo_divergencia:
                status_final_log = "AVULSO (SEM CONTRATO)" if is_avulso else "KIT (IMUNE)" if is_kit else "EXCEDENTE (IS_EXCHANGE)" if is_excedente else "ALUGUEL NORMAL"
                log_nao_match.append({
                    "TOMBO": tombo, "EQUIPAMENTO_CSV": row_csv.get('EQUIPAMENTO_NOME', 'NÃO INFORMADO'),
                    "ID_CLIENTE_LEGADO": cli_legado_id, "ID_CLIENTE_NOVO": recipient_id,
                    "CONTRACT_ID_CSV": csv_contract_id if csv_contract_id else "VAZIO", "CONTRATO_RESOLVIDO": contrato_id_res if contrato_id_res else "NENHUM (AVULSO)",
                    "ITEM_CSV": row_csv.get('ITEM_DO_CONTRATO', 'VAZIO'), "DESC_ITEM_CSV": row_csv.get('DESCRICAO_ITEM', 'VAZIO'),
                    "ITEM_RESOLVIDO_ID": item_id_res if item_id_res else "NENHUM", "STATUS_FINAL": status_final_log, "MOTIVO_EXATO": motivo_divergencia,
                    "IS_EXTRA_KIT": flag_kit_log, "IS_AVULSO": flag_avulso_log,
                    "ORIGEM_CLASSIFICACAO": origem_classificacao,
                })
            elif item_remapeado:
                log_nao_match.append({
                    "TOMBO": tombo,
                    "EQUIPAMENTO_CSV": row_csv.get('EQUIPAMENTO_NOME', 'NÃO INFORMADO'),
                    "ID_CLIENTE_LEGADO": cli_legado_id,
                    "ID_CLIENTE_NOVO": recipient_id,
                    "CONTRACT_ID_CSV": csv_contract_id,
                    "CONTRATO_RESOLVIDO": contrato_id_res,
                    "ITEM_CSV": row_csv.get('ITEM_DO_CONTRATO', 'VAZIO'),
                    "ITEM_ID_CSV_ORIGINAL": item_id_original,
                    "ITEM_RESOLVIDO_ID": item_id_res,
                    "STATUS_FINAL": "ITEM REMAPEADO POR ALIAS",
                    "MOTIVO_EXATO": "ID do item do Parquet não existe no contrato atual; remapeado pelo alias do item.",
                    "IS_EXTRA_KIT": flag_kit_log, "IS_AVULSO": flag_avulso_log,
                    "ORIGEM_CLASSIFICACAO": origem_classificacao,
                })

            usr_id = int(row_mov['usuario_id']) if pd.notna(row_mov['usuario_id']) and row_mov['usuario_id'] != 0 else 1
            dt_mov = row_mov['data_movimento'] if pd.notna(row_mov['data_movimento']) else self.now

            if is_avulso:
                detalhes_item = "Movimento Avulso (Cliente sem contrato ativo)"
            elif is_kit and materializar_kit:
                detalhes_item = f"Equipamento Kit (item portador: {item_id_res})"
            elif is_kit:
                detalhes_item = "Equipamento Kit (Imune a saldo, atrelado ao primeiro item do contrato)"
            elif is_excedente:
                detalhes_item = "Equipamento Excedente (Contrato sem saldo)"
            elif not teve_match_perfeito:
                detalhes_item = "Item Extra Oficial (Fallback de Contrato/Item)"
            else:
                detalhes_item = None

            # A organização do próprio movimento prevalece; demais cadastros são fallback.
            org_id_resolvida = (
                descobrir_id_organizacao_destino(row_mov['orgao_id']) if pd.notna(row_mov.get('orgao_id')) else
                dict_contract_org.get(contrato_id_res)
                or dict_customer_org.get(recipient_id)
                or dict_equip_org.get(equipment_id_ref)
                or 1115
            )
            id_legado_origem = int(row_mov['id'])

            self.registrar_movimento(
                id_final=id_legado_origem,
                recipient_id=recipient_id,
                cliente_final_address_id=self.dados["dict_endereco_por_legacy_client"].get(cli_legado_id),
                usuario_id=usr_id,
                organization_id=int(org_id_resolvida),
                mov_date=dt_mov,
                deleted_at_mov=row_mov['deleted_at'] if pd.notna(row_mov['deleted_at']) else None,
                contrato_id=contrato_id_res,
                contrato_item_id=item_id_res,
                equipment_id_ref=equipment_id_ref,
                status_shipment=2,
                tipo_movimento_id=7 if is_avulso else 1,
                operation_type='AVULSO' if is_avulso else 'ALUGUEL',
                status_equipment_id=2,
                history_reason='SHIPPING_CONFIRMED_SEPARATE' if is_avulso else 'SHIPPING_CONFIRMED_RENT',
                forcar_extra=False,
                is_exchange=is_excedente,
                is_kit_override=True if materializar_kit else None,
                type_id_override=kit_tipo if materializar_kit else None,
                alias_item=str(row_csv.get('ITEM_DO_CONTRATO')).strip() if pd.notna(row_csv.get('ITEM_DO_CONTRATO')) else None,
                alias_movimento=row_csv.get('EQUIPAMENTO_NOME'),
                details_capa=f"Gerado por migração: registro legado {id_legado_origem}",
                details_item=detalhes_item,
                forcar_atualizacao_parque=True
            )
            self.dados.setdefault("migrated_legacy_movement_item_ids", set()).add(int(row_mov['legacy_movement_item_id']))

        if log_nao_match:
            print(f"📝 {len(log_nao_match)} regras comerciais processadas. Salvando log...")
            pd.DataFrame(log_nao_match).to_csv("log_divergencias_aluguel.csv", index=False, encoding="utf-8")
            print("   📄 Log salvo em 'log_divergencias_aluguel.csv'")

        if rejeicoes:
            raise RuntimeError(
                f"{len(rejeicoes)} linha(s) rejeitada(s) por flags incoerentes no Parquet: "
                f"{rejeicoes[:5]}. O arquivo não deveria ter sido publicado; "
                "corrija as flags no gerador e republique."
            )

        self._salvar_relatorio_clientes_sem_contrato(clientes_sem_contrato)

        if self.novo_formato_kits:
            self._salvar_relatorio_kits()
            
        print(f"   ⏭️ Ignorados por substituição (último movimento): "
              f"{len(getattr(self, 'tombos_ignorados_substituicao', ()))}")
        print(f"   ⏩ Ignorados por outros motivos: {rejeitados}")

        self.salvar_movimentos_banco()
        self.atualizar_equipamentos_banco(id_status_equipamento=2, lista_dicionarios=self.equipamentos_alterados)
        self._atualizar_saldos_mysql()
        
def executar(eng_novo, eng_legado):
    from movimentos.migracao_aluguel import resetar_saldo_contract_items, carregar_dados_compartilhados
    print("\n" + "="*70 + "\n🚀 MODO DEBUG: Disparando teste isolado de ALUGUEL\n" + "="*70)
    print("\n🧹 Executando faxina e reset de saldos...\n🔄 Ajustando regras de negócio pré-migração...")
    resetar_saldo_contract_items(eng_novo)
    print("\n🧠 Carregando dados compartilhados na RAM (Caches)...")
    dados_ram = carregar_dados_compartilhados(eng_legado, eng_novo)
    MigracaoAluguel(eng_novo, eng_legado, dados_ram, start_counter=1).executar()
