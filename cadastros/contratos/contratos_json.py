"""Contrato de dados entre o app de extração e a migração de contratos.

A extração (humana + agentes) grava um JSON por contrato em
``docs/contratos_json``. A migração não lê planilhas: ela valida esses
arquivos e carrega o banco.

Este módulo concentra apenas o que é comum aos dois lados: enums, mapa de
organizações, normalização e leitura de tipos.
"""
from __future__ import annotations

import json
import os
import re
import unicodedata
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

# Resolvido a partir do repositório, não do diretório corrente. Pode ser
# sobrescrito por CONTRATOS_JSON_DIR ou pela flag --raiz para carregar um
# lote entregue em outra pasta sem precisar movê-lo.
RAIZ_PADRAO = Path(
    os.getenv('CONTRATOS_JSON_DIR')
    or (Path(__file__).resolve().parents[2] / 'docs' / 'contratos_json')
)

# A pasta do JSON é a chave canônica da organização no lado da extração.
ORGANIZACOES = {
    'ALUCOM': {'cnpj': '01628251000188', 'organization_id': 1115},
    'MOREIA': {'cnpj': '03420933000126', 'organization_id': 1122},
    'IP': {'cnpj': '31810764000176', 'organization_id': 1311},
    'AS_SISTEMAS': {'cnpj': '63320667000191', 'organization_id': 1378},
}
ORGANIZACAO_POR_ID = {
    dados['organization_id']: alias for alias, dados in ORGANIZACOES.items()
}
ORGANIZACAO_POR_CNPJ = {
    dados['cnpj']: alias for alias, dados in ORGANIZACOES.items()
}
PASTAS = tuple(ORGANIZACOES)

# Nomes aceitos para a pasta de cada organização. A entrega pode vir como
# "contratos/Alucom", "contratos/AS" etc.; a carga normaliza caixa, acentos e
# pontuação e mapeia para a chave canônica.
ALIAS_PASTAS = {
    'ALUCOM': 'ALUCOM',
    'MOREIA': 'MOREIA',
    'IP': 'IP',
    'AS': 'AS_SISTEMAS',
    'AS_SISTEMAS': 'AS_SISTEMAS',
}
PASTAS_POR_CHAVE = {
    re.sub(r'[^A-Z0-9]', '', chave.upper()): valor
    for chave, valor in ALIAS_PASTAS.items()
}


def organizacao_da_pasta(nome):
    """Devolve a chave canônica da organização ou ``None`` se não for pasta dela."""
    chave = re.sub(r'[^A-Z0-9]', '', str(nome or '').upper())
    return PASTAS_POR_CHAVE.get(chave)


TIPOS_CONTRATO = {
    'LICITACAO': 1,
    'PESSOA_JURIDICA': 2,
    'PESSOA_FISICA': 3,
}
STATUS_CONTRATO = {
    'AGUARDANDO_INICIO': 1,
    'EM_ANDAMENTO': 2,
    'ENCERRADO': 3,
}
TIPOS_ADITIVO = {
    'CADASTRO': 1,
    'ADITIVO_DE_PRAZO': 2,
    'ADITIVO_DE_QUANTIDADE': 3,
    'ADITIVO_DE_REAJUSTE': 4,
    'ADITIVO_DE_SUPRESSAO': 5,
    'ADITIVO_MODIFICACAO_DE_ITEM': 6,
    'APOSTILAMENTO': 7,
}
TIPOS_ADITIVO_POR_ID = {valor: chave for chave, valor in TIPOS_ADITIVO.items()}
TIPOS_CONTRATO_POR_ID = {valor: chave for chave, valor in TIPOS_CONTRATO.items()}
STATUS_CONTRATO_POR_ID = {valor: chave for chave, valor in STATUS_CONTRATO.items()}

SCHEMA_VERSION = 1


class ContratoJsonInvalido(Exception):
    """Um ou mais arquivos não respeitam o contrato de dados."""

    def __init__(self, erros):
        self.erros = list(erros)
        super().__init__(
            f'{len(self.erros)} problema(s) nos JSONs de contrato:\n'
            + '\n'.join(f'  - {erro}' for erro in self.erros)
        )


def normalizar(valor) -> str:
    """Chave estável para linhagem: sem acento, minúscula, não-alfanumérico
    vira hífen."""
    texto = unicodedata.normalize('NFKD', str(valor or ''))
    texto = ''.join(c for c in texto if not unicodedata.combining(c))
    texto = re.sub(r'[^a-z0-9]+', '-', texto.casefold())
    return texto.strip('-')


def chave_alias(valor) -> str:
    """Mesma comparação usada pelos caches de clientes (caixa e acento não
    contam, pontuação vira espaço)."""
    texto = unicodedata.normalize('NFKD', str(valor or ''))
    texto = ''.join(c for c in texto if not unicodedata.combining(c))
    texto = re.sub(r'[^A-Za-z0-9]+', ' ', texto)
    return ' '.join(texto.upper().split())


# De/para curado dos aliases que os JSONs usam mas que não existem como
# customer com o mesmo nome. O valor é o alias do customer que representa o
# órgão (nunca um id, que muda a cada recarga do cadastro) e a organização
# onde ele deve ser procurado. Vale para qualquer contratante; quando o mesmo
# alias aponta para clientes diferentes conforme o contratante, use
# ``DE_PARA_CLIENTES_POR_ORGANIZACAO``.
_DE_PARA_CLIENTES_BRUTO = [
    # ICÓ — a planilha traz nomes longos; os customers canônicos são os filhos
    # da raiz PREFEITURA MUNICIPAL DE ICÓ (org. 1122).
    ('MUNICÍPIO DE ICÓ', 'PREFEITURA MUNICIPAL DE ICÓ', 1122),
    ('MUNICÍPIO DE ICO', 'PREFEITURA MUNICIPAL DE ICÓ', 1122),
    ('CONTROLADORIA GERAL', 'CONTROLADORIA GERAL DO MUNICÍPIO DE ICÓ', 1122),
    ('COTRAN - CENTRO DE OPERAÇÕES DE TRÂNSITO',
     'CENTRO DE OPERACAO DE TRANSITO AUTARQUIA MUNICIPAL DE ICO  - CE', 1122),
    ('GABINETE DA PREFEITA  DO MUNICIPIO DE ICÓ/CE',
     'GABINETE DO PREFEITO DO MUNICIPIO DE ICO', 1122),
    ('PROCURADORIA GERAL  DO MUNICIPIO DE ICÓ/CE',
     'PROCURADORIA GERAL  DO MUNICIPIO DE ICÓ', 1122),
    ('SECRETARIA DE ADMINISTRAÇÃO E FINANÇAS  DO MUNICIPIO DE ICÓ/CE',
     'SECRETARIA DE ADMINISTRAÇÃO E FINANÇAS MUNICIPIO DE ICÓ', 1122),
    ('SECRETARIA DE AGRICULTURA E RECURSOS HÍDRICOS DO MUNICIPIO DE ICÓ/CE - SEDAGRH',
     'SECRETARIA DE DESENVOLVIMENTO DA AGRICULTURA E RECURSOS HÍDRICOS MUNICIPIO DE ICÓ',
     1122),
    ('SECRETARIA DE DESENV. ECONÔMICO, CULTURA E TURISMO DO MUNICIPIO DE ICÓ/CE',
     'SECRETARIA DE DESENVOLVIMENTO ECONÔMICO, CULTURA E TURISMO DO MUNICIPIO DE ICÓ',
     1122),
    ('SECRETARIA DE DESENVOLVIMENTO URBANO E INFRAESTRUTURA DO MUNICIPIO DE ICÓ/CE',
     'SECRETARIA DE DESENVOLVIMENTO URBANO E INFRAESTRUTURA MUNICIPIO DE ICÓ', 1122),
    ('SECRETARIA DE EDUCAÇÃO DO MUNICIPIO DE ICÓ/CE',
     'SECRETARIA MUNICIPAL DE EDUCACAO DO MUNICIPIO DE ICÓ', 1122),
    ('SECRETARIA DE SAÚDE DO MUNICIPIO DE ICÓ/CE',
     'SECRETARIA DE SAÚDE MUNICIPIO DE ICÓ', 1122),
    ('SECRETARIA DO ESPORTE E JUVENTUDE DO MUNICIPIO DE ICÓ/CE',
     'SECRETARIA DO ESPORTE E JUVENTUDE DO MUNICIPIO DE ICÓ', 1122),
    ('SECRETARIA DO TRABALHO E ASSISTÊNCIA SOCIAL DO MUNICIPIO DE ICÓ/CE',
     'SECRETARIA DO TRABALHO E ASSISTÊNCIA SOCIAL DO MUNICIPIO DE ICÓ', 1122),
    ('Superintendência Municipal de Defesa do Meio Ambiente - SUDEMA - DO MUNICIPIO DE ICÓ/CE',
     'SUPERINTENDÊNCIA MUNICIPAL DE DEFESA DO MEIO AMBIENTE DE ICÓ - SUDEMA', 1122),
    # ARACOIABA — aliases genéricos de secretaria; o contratante é sempre
    # PREFEITURA MUNICIPAL DE ARACOIABA nesses contratos.
    ('P.M. ARACOIABA – SEC. DE SAÚDE',
     'SECRETARIA DE SAÚDE DO MUNICIPIO DE ARACOIABA', 1122),
    ('SECRETARIA DE EDUCAÇÃO',
     'SECRETARIA DE EDUCAÇÃO DO MUNICIPIO DE ARACOIABA', 1122),
    ('SECRETARIA DE SAÚDE', 'SECRETARIA DE SAÚDE DO MUNICIPIO DE ARACOIABA', 1122),
    ('SECRETARIA DE SAÚDE -FMS',
     'SECRETARIA DE SAÚDE DO MUNICIPIO DE ARACOIABA', 1122),
    ('SECRETARIA DE ASSISTÊNCIA SOCIAL',
     'SECRETARIA DE ASSISTENCIA SOCIAL DO MUNICIPIO DE ARACOIABA', 1122),
    ('SECRETARIA DE PROTEÇÃO SOCIAL E CIDADANIA',
     'SECRETARIA DE ASSISTENCIA SOCIAL DO MUNICIPIO DE ARACOIABA', 1122),
    ('SECRETARIA DE PLANEJAMENTO E GESTÃO',
     'SECRETARIA DE PLANEJAMENTO E GESTÃO DO MUNICIPIO DE ARACOIABA', 1122),
    ('SECRETARIADE DESENVOLVIMENTO RURAL',
     'SECRETARIA DE DESENVOLVIMENTO RURAL DO MUNICIPIO DE ARACOIABA', 1122),
    ('SECRETARIA DE DESENVOLVIMENTO RURAL',
     'SECRETARIA DE DESENVOLVIMENTO RURAL DO MUNICIPIO DE ARACOIABA', 1122),
    ('SECRETARIA DE FINANÇAS', 'SECRETARIA DE FINANÇAS DO MUNICIPIO DE ARACOIABA', 1122),
    ('SECRETARIA DE FINANÇAS, PLANEJAMENTO E GESTÃO',
     'SECRETARIA DE FINANÇAS, PLANEJAMENTO E GESTÃO DO MUNICIPIO DE ARACOIABA', 1122),
    ('SECRETARIA DE CULTURA', 'SECRETARIA DE CULTURA DO MUNICIPIO DE ARACOIABA', 1122),
    ('SECRETARIA DE CONTROLADORIA', 'CONTROLADORIA DO MUNICIPIO DE ARACOIABA', 1122),
    ('SECRETARIA DE DESENVOLVIMENTO ECONÔMICO, TRABALHO E TECNOLOGIA',
     'SECRETARIA DESENVOLVIMENTO ECONOMICO TRABALHO E TECNOLOGIA DO MUNICIPIO DE ARACOIABA',
     1122),
    ('INFRAESTRUTURA, URBANISMO E MEIO AMBIENTE',
     'SECRETARIA DE INFRAESTRUTURA DO MUNICIPIO DE ARACOIABA', 1122),
    ('SECRETARIA DE GABINETE, GOVERNO E SEGURANÇA',
     'GABINETE DO PREFEITO DO MUNICIPIO DE ARACOIABA', 1122),
    ('SECRETARIA DE POLITICAS PUBLICAS PARA AS MULHERES',
     'SECRETARIA DE POLITICAS PUBLICAS PARA MULHERES MUNICIPIO DE ARACOIABA', 1122),
    ('SECRETARIA DE DE GOVERNO E MOVIMENTOS SOCIAIS',
     'GABINETE DO PREFEITO DO MUNICIPIO DE ARACOIABA', 1122),
    # EUSÉBIO — customer raiz é PREFEITURA MUNICIPAL DO EUSEBIO.
    ('PREFEITURA MUNICIPAL DE EUSÉBIO', 'PREFEITURA MUNICIPAL DO EUSEBIO', 1122),
    ('SECRETARIA DE SEGURANÇA PUBLICA E CIDADANIA',
     'SECRETARIA DE SEGURANÇA PUBLICA DO MUNICIPIO DE EUSEBIO', 1122),
    ('SECRETARIA DE DESENVOLVIMENTO SOCIAL - SDS',
     'SECRETARIA DE DESENVOLVIMENTO SOCIAL  DO MUNICIPIO DE EUSEBIO', 1122),
    ('SECRETARIA DE OBRAS E SERVIÇOS PÚBLICOS',
     'SECRETARIA DE OBRAS E SERVIÇOS PÚBLICOS DO MUNICIPIO DO EUSEBIO', 1122),
    # Eusébio não tem filho de Cultura na organização 1122; o customer de
    # Cultura/Turismo do Eusébio está na organização 1115 (pendência registrada).
    ('SECRETARIA DE CULTURA E TURISMO',
     'P M DE EUSEBIO - SECRETARIA DE CULTURA E TURISMO', 1115),
    # ARACATI — destinatário da planilha; é filho da prefeitura de Aracati.
    ('PRFEITURA MUNICIPAL DE ARACATI - SECRETARIA DE SAÚDE 2 (2021) - TESTE',
     'SECRETARIA DE SAUDE DO MUNICIPIO DE ARACATI', 1115),
    # Raízes de contratos entregues em JSON cujo nome difere do customer
    # canônico no refatorado. A raiz identifica o município e é única, então
    # fica no de/para global.
    ('MUNICÍPIO DE CEDRO', 'PREFEITURA MUNICIPAL DE CEDRO', 1122),
    ('P.M. ARACOIABA – SEC. DE A. SOCIAL',
     'SECRETARIA DE ASSISTENCIA SOCIAL DO MUNICIPIO DE ARACOIABA', 1122),
    ('P.M. ARACOIABA – SEC. DE EDUCAÇÃO',
     'SECRETARIA DE EDUCAÇÃO DO MUNICIPIO DE ARACOIABA', 1122),
    ('PREFEITURA MUNICIPAL DE JUAZEIRO DO NORTE',
     'PREFEITURA MUNICIPAL DE JUAZEIRO', 1122),
    ('O Município de Barbalha', 'PREFEITURA MUNICIPAL DE BARBALHA', 1122),
    ('O Município de Caucaia', 'PREFEITURA MUNICIPAL DE CAUCAIA', 1115),
    ('MUNICÍPIO DE GRANJA - CÂMARA MUNICIPAL',
     'PREFEITURA MUNICIPAL DE GRANJA', 1122),
    # Raízes absorvidas por outra cópia da mesma prefeitura no rerun. O alias
    # antigo deixa de existir como customer; os contratos que ainda o usam
    # precisam apontar para o alias canônico da raiz alvo.
    ('PREFEITURA DE CANINDÉ', 'PREFEITURA MUNICIPAL DE CANINDÉ', 1115),
    ('PREFEITURA MUNICIPAL DO CRATO', 'PREFEITURA MUNICIPAL DE CRATO', 1115),
    ('PREFEITURA MUNICIPAL DE REDENÇÃO - CE',
     'PREFEITURA MUNICIPAL DE REDENÇÃO', 1122),
    ('PM SÃO LUÍS', 'PREFEITURA MUNICIPAL DE SÃO LUÍS', 1122),
]

DE_PARA_CLIENTES = {
    chave_alias(alias): (alias_alvo, organization_id)
    for alias, alias_alvo, organization_id in _DE_PARA_CLIENTES_BRUTO
}

# Exceções por contratante: Moreia (1122) não tem filho de Gabinete em
# Maranguape; aponta para a própria raiz (o vínculo continua na org).
_DE_PARA_CLIENTES_POR_ORGANIZACAO_BRUTO = [
    (1115, 'GABINETE DO PREFEITO', 'GABINETE - MARANGUAPE', 1115),
    (1122, 'GABINETE DO PREFEITO', 'PREFEITURA MUNICIPAL DE MARANGUAPE', 1122),
    # Tauá não tem raiz na MOREIA (o cadastro canônico é da ALUCOM/1115).
    # Sem isto o alias cai em "outra organização ambígua" (157 x 158) e a
    # escolha fica dependente do menor id.
    (1122, 'PREFEITURA MUNICIPAL DE TAUÁ',
     'PREFEITURA MUNICIPAL DE TAUA', 1115),
]

DE_PARA_CLIENTES_POR_ORGANIZACAO = {
    (organization_id, chave_alias(alias)): (alias_alvo, org_alvo)
    for organization_id, alias, alias_alvo, org_alvo
    in _DE_PARA_CLIENTES_POR_ORGANIZACAO_BRUTO
}

# O mesmo alias de destinatário pode pertencer a municípios diferentes na
# mesma organização (ex.: "SECRETARIA MUNICIPAL DE SAÚDE" em Crato, Granja e
# Barbalha). A chave inclui o alias do contratante (raiz do contrato) para
# desambiguar e tem precedência sobre o de/para por organização e o global.
# Isso também evita que genéricos como "SECRETARIA DE SAÚDE" caiam no de/para
# global de outro município.
_DE_PARA_CLIENTES_POR_CONTRATANTE_BRUTO = [
    # CEDRO — raiz sem os nomes canônicos; sem filho de Finanças (vai à raiz).
    ('MUNICÍPIO DE CEDRO', 'SECRETARIA DE SAÚDE',
     'SECRETARIA DE SAÚDE MUNICIPIO DE CEDRO', 1122),
    ('MUNICÍPIO DE CEDRO', 'SECRETARIA DE FINANÇAS',
     'PREFEITURA MUNICIPAL DE CEDRO', 1122),
    ('MUNICÍPIO DE CEDRO', 'GABINETE DO PREFEITO',
     'GABINETE DO PREFEITO DO MUNICIPIO DE CEDRO', 1122),
    # ACOPIARA — contratos 2021.11.23.x; filho correspondente é o conjunto
    # "-CONT 2021.11.23.NN" (sob a raiz ACOPIARA 2026).
    ('PREFEITURA MUNICIPAL DE ACOPIARA', 'GABINETE DO PREFEITO',
     'GABINETE DO PREFEITO DO MUNICIPIO DE ACOPIARA-CONT 2021.11.23.01', 1122),
    ('PREFEITURA MUNICIPAL DE ACOPIARA', 'SECRETARIA DE ADMINISTRAÇÃO E FINANÇAS',
     'SECRETARIA DE ADMINISTRAÇÃO E FINANÇAS DE ACOPIARA - CONT 2021.11.23.02',
     1122),
    ('PREFEITURA MUNICIPAL DE ACOPIARA', 'SECRETARIA DE EDUCAÇÃO',
     'SECRETARIA DE EDUCAÇÃO DO MUNICIPIO DE ACOPIARA-CONT 2021.11.23.03', 1122),
    ('PREFEITURA MUNICIPAL DE ACOPIARA', 'SECRETARIA DE INFRAESTRUTURA',
     'SECRETARIA DE INFRAESTRUTURA DO MUNICIPIO DE ACOPIARA-CONT 2021.11.23.04',
     1122),
    ('PREFEITURA MUNICIPAL DE ACOPIARA',
     'SECRETARIA DE AGRICULTURA E DESENVOLVIMENTO SUSTENTÁVEL',
     'SECRETARIA DE AGRICULTURA DO MUNICIPIO DE ACOPIARA-CONT 2021.11.23.05',
     1122),
    ('PREFEITURA MUNICIPAL DE ACOPIARA',
     'SECRETARIA DE CULTURA, ESPORTE E JUVENTUDE',
     'SECRETARIA DE CULTURA DO MUNICIPIO DE ACOPIARA-CONT 2021.11.23.06', 1122),
    ('PREFEITURA MUNICIPAL DE ACOPIARA', 'SECRETARIA DO MEIO AMBIENTE',
     'SECRETARIA DO MEIO AMBIENTE  DO MUNICIPIO DE ACOPIARA-CONT 2021.11.23.07',
     1122),
    ('PREFEITURA MUNICIPAL DE ACOPIARA',
     'SUPERINTENDÊNCIA DE TRANSPORTE E TRÂNSITO,',
     'SUPERINTENDÊNCIA DE TRANSPORTE E TRÂNSITO MUNICIPIO DE ACOPIARA-CONT  2021.11.23.08',
     1122),
    # BARBALHA — sem filhos de Meio Ambiente na org 1122 (está na 1115).
    ('PREFEITURA MUNICIPAL DE BARBALHA', 'SECRETARIA MUNICIPAL DE DESENVOLVIMENTO ECONÔMICO',
     'SECRETARIA DE DESENVOLVIMENTO ECONÔMICO DO MUNICIPIO DE BARBALHA', 1122),
    ('PREFEITURA MUNICIPAL DE BARBALHA',
     'SECRETARIA MUNICIPAL DO TRABALHO E DESENVOLVIMENTO SOCIAL',
     'SECRETARIA DE DESENV. SOCIAL DO MUN. DE BARBALHA', 1122),
    ('PREFEITURA MUNICIPAL DE BARBALHA', 'SECRETARIA MUNICIPAL DE SAÚDE',
     'SECRETARIA DE SAÚDE DO MUNICÍPIO DE BARBALHA', 1122),
    ('PREFEITURA MUNICIPAL DE BARBALHA', 'SECRETARIA MUNICIPAL DE DESENVOLVIMENTO AGRÁRIO',
     'SECRETARIA DE DESENVOLVIMENTO AGRARIO DO MUNICIPIO DE BARBALHA', 1122),
    ('PREFEITURA MUNICIPAL DE BARBALHA', 'SECRETARIA MUNICIPAL DE ESPORTE E JUVENTUDE',
     'SECRETARIA DE ESPORTE E JUVENTUDE DO MUNICIPIO DE BARBALHA', 1122),
    ('PREFEITURA MUNICIPAL DE BARBALHA', 'PROCURADORIA GERAL DO MUNICÍPIO',
     'PROCURADORIA GERAL DO MUNICIPIO DE BARBALHA', 1122),
    ('PREFEITURA MUNICIPAL DE BARBALHA', 'SECRETARIA MUNICIPAL DE GOVERNO',
     'SECRETARIA DE GOVERNO DO MUNICIPIO DE BARBALHA', 1122),
    ('PREFEITURA MUNICIPAL DE BARBALHA', 'SECRETARIA MUNICIPAL DE EDUCAÇÃO',
     'SECRETARIA DE EDUCAÇÃO DO MUNICIPIO DE BARBALHA', 1122),
    ('PREFEITURA MUNICIPAL DE BARBALHA', 'SECRETARIA MUNICIPAL DE CULTURA E TURISMO',
     'SECRETARIA DE CULTURA E TURISMO DO MUNICIPIO DE BARBALHA', 1122),
    ('PREFEITURA MUNICIPAL DE BARBALHA',
     'SECRETARIA MUNICIPAL DE MEIO AMBIENTE E RECURSOS HÍDRICOS',
     'P M DE BARBALHA - SEC MEIO AMBIENTE E REC HIDRICOS', 1115),
    ('PREFEITURA MUNICIPAL DE BARBALHA', 'SECRETARIA MUNICIPAL DE INFRAESTRUTURA E OBRAS',
     'SECRETARIA MUNICIPAL DE INFRAESTRUTURA E OBRAS DO MUNICIPIO DE BARBALHA', 1122),
    ('PREFEITURA MUNICIPAL DE BARBALHA', 'O Município de Barbalha',
     'PREFEITURA MUNICIPAL DE BARBALHA', 1122),
    # BARROQUINHA — só existem customers "NÃO LOCALIZADOS" na org 1115; sem
    # filho de Juventude/Cultura, cai na raiz.
    ('PREFEITURA MUNICIPAL DE BARROQUINHA',
     'SECRETARIA DE PLANEJAMENTO, ADMINISTRAÇÃO E FINANÇAS',
     'P. M. DE BARROQUINHA -  FINANÇAAS/GABINETE -  NÃO LOCALIZADOS', 1115),
    ('PREFEITURA MUNICIPAL DE BARROQUINHA',
     'SECRETARIA DE INFRAESTRUTURA E SERV. PÚBLICOS',
     'P. M. DE BARROQUINHA - SEINFRA -  NÃO LOCALIZADOS', 1115),
    ('PREFEITURA MUNICIPAL DE BARROQUINHA',
     'SECRETARIA DE TURISMO, MEIO AMBIENTE, DESENVOLVIMENTO RURAL E PESCA',
     'P. M. DE BARROQUINHA TURISMO -  NÃO LOCALIZADO', 1115),
    ('PREFEITURA MUNICIPAL DE BARROQUINHA',
     'SECRETARIA DO TRABALHO, DESENVOLVIMENTO SOCIAL E DIREITOS HUMANOS',
     'P. M. DE BARROQUINHA - AÇÃO SOCIAL -  NÃO LOCALIZADO', 1115),
    ('PREFEITURA MUNICIPAL DE BARROQUINHA', 'SECRETARIA DE EDUCAÇÃO',
     'P. M. BARROQUINHA - EDUCAÇÃO  NÃO LOCALIZADO', 1115),
    ('PREFEITURA MUNICIPAL DE BARROQUINHA', 'SECRETARIA DE SAÚDE',
     'P. M. DE BARROQUINHA - SAÚDE -  NÃO LOCALIZADOS', 1115),
    ('PREFEITURA MUNICIPAL DE BARROQUINHA', 'SECRETARIA DA JUVENTUDE, ESPORTE E LAZER',
     'PREFEITURA MUNICIPAL DE BARROQUINHA', 1115),
    ('PREFEITURA MUNICIPAL DE BARROQUINHA', 'SECRETARIA DE CULTURA',
     'PREFEITURA MUNICIPAL DE BARROQUINHA', 1115),
    ('PREFEITURA MUNICIPAL DE BARROQUINHA', 'GABINETE DO PREFEITO',
     'P. M. DE BARROQUINHA -  FINANÇAAS/GABINETE -  NÃO LOCALIZADOS', 1115),
    # BATURITÉ — evita que "SECRETARIA DE SAÚDE" caia no de/para global.
    ('PREFEITURA MUNICIPAL DE BATURITÉ', 'SECRETARIA DE SAÚDE',
     'SECRETARIA DA SAÚDE - BATURITE', 1122),
    # CAMOCIM — Conservação está na org 1115; Saúde na 1122.
    ('PREFEITURA MUNICIPAL DE CAMOCIM', 'SECRETARIA DE CONSERVAÇÃO E SERVIÇOS PUBLICOS',
     'SECRETARIA DE CONSERVAÇÃO E SERVIÇOS PUBLICOS DO MUNICÍPIO DE CAMOCIM-CE',
     1115),
    ('PREFEITURA MUNICIPAL DE CAMOCIM', 'SECRETARIA DE SAÚDE',
     'SECRETARIA DE SAÚDE MUNICIPIO DE CAMOCIM', 1122),
    # CAUCAIA — customers na org 1115; sem filho único de "O Município".
    ('PREFEITURA MUNICIPAL DE CAUCAIA', 'O Município de Caucaia',
     'PREFEITURA MUNICIPAL DE CAUCAIA', 1115),
    ('PREFEITURA MUNICIPAL DE CAUCAIA', 'SECRETARIA MUNICIPAL DE SEGURANÇA PÚBLICA',
     'P M DE CAUCAIA - SEC DE   SEGURANÇA PUBLICA - DEFESA CIVIL', 1115),
    # GRANJA — sem filho de Desenvolvimento Agrário nem Câmara; cai na raiz.
    ('PREFEITURA MUNICIPAL DE GRANJA', 'SECRETARIA DE ADMINISTRAÇÃO',
     'SECRETARIA DE ADMINISTRACAO DO MUNICIPIO DE GRANJA', 1122),
    ('PREFEITURA MUNICIPAL DE GRANJA', 'SECRETARIA DE SAÚDE',
     'SECRETARIA DE SAUDE DO MUNICIPIO DE GRANJA', 1122),
    ('PREFEITURA MUNICIPAL DE GRANJA', 'SECRETARIA MUNICIPAL DE SAUDE',
     'SECRETARIA DE SAUDE DO MUNICIPIO DE GRANJA', 1122),
    ('PREFEITURA MUNICIPAL DE GRANJA', 'SECRETARIA MUNICIPAL DE ADMINISTRAÇÃO',
     'SECRETARIA DE ADMINISTRACAO DO MUNICIPIO DE GRANJA', 1122),
    ('PREFEITURA MUNICIPAL DE GRANJA', 'SECRETARIA MUNICIPAL DE INFRAESTRUTURA',
     'SECRETARIA DE INFRAESTRUTURA DO MUNICIPIO DE GRANJA', 1122),
    ('PREFEITURA MUNICIPAL DE GRANJA', 'SECRETARIA MUNICIPAL DE CULTURA',
     'SECRETARIA DE CULTURA DO MUNICIPIO DE GRANJA', 1122),
    ('PREFEITURA MUNICIPAL DE GRANJA', 'SECRETARIA MUNICIPAL DE DESV. AGRÁRIO',
     'PREFEITURA MUNICIPAL DE GRANJA', 1122),
    ('PREFEITURA MUNICIPAL DE GRANJA',
     'SECRETARIA MUNICIPAL DE SEGURANÇA E DEFESA DA CIDADANIA',
     'SECRETARIA DE SEGURANÇA PÚBLICA DO MUNICIPIO DE GRANJA', 1122),
    ('PREFEITURA MUNICIPAL DE GRANJA',
     'SECRETARIA MUNICIPAL DE EDUCAÇÃO,JUVENTUDE, DESPORTO E LASER',
     'SECRETARIA DE EDUCAÇÃO MUNICIPIO DE GRANJA', 1122),
    ('PREFEITURA MUNICIPAL DE GRANJA', 'SECRETARIA MUNICIPAL DE SAÚDE',
     'SECRETARIA DE SAUDE DO MUNICIPIO DE GRANJA', 1122),
    ('PREFEITURA MUNICIPAL DE GRANJA',
     'SECRETARIA MUNICIPAL DO TRABALHO E ASSISTENCIA SOCIAL',
     'SECRETARIA DE ASSISTENCIA SOCIAL DO MUNICIPIO DE GRANJA', 1122),
    ('PREFEITURA MUNICIPAL DE GRANJA',
     'SAAE - SERVIÇO AUTÔNOMO DE ÁGUA E ESGOTO DO MUNICÍPIO DE GRANJA',
     'SAAE  - SERVIÇO AUTONOMO DE AGUA E ESGOTO MUNIC GRANJA', 1122),
    # JUAZEIRO DO NORTE — Memorial e Meio Ambiente estão na org 1115.
    ('PREFEITURA MUNICIPAL DE JUAZEIRO DO NORTE', 'Autarquia Municipal do Meio Ambiente',
     'AUTARQUIA MUNICIPAL DO MEIO AMBIENTE DO MUNICIPIO DE JUAZEIRO DO NORTE', 1122),
    ('PREFEITURA MUNICIPAL DE JUAZEIRO DO NORTE', 'Fundação Memorial Padre Cícero',
     'MEMORIAL PADRE CICERO - JUAZEIRO', 1115),
    ('PREFEITURA MUNICIPAL DE JUAZEIRO DO NORTE', 'Gabinete do Prefeito',
     'GABINETE DO PREFEITO DO MUNICIPIO DE JUAZEIRO DE NORTE', 1122),
    ('PREFEITURA MUNICIPAL DE JUAZEIRO DO NORTE', 'Guarda Civil Metropolitana',
     'GUARDA CIVIL METROLITANA DO MUNICIPIO DO JUAZEIRO DO NORTE', 1122),
    ('PREFEITURA MUNICIPAL DE JUAZEIRO DO NORTE', 'Procuradoria Geral do Município',
     'PROCURADORIA GERAL DO MUNICIPIO DE JUAZEIRO DO NORTE', 1122),
    ('PREFEITURA MUNICIPAL DE JUAZEIRO DO NORTE',
     'Secretaria Municipal de Agricultura e Abastecimento',
     'SECRETARIA DE AGRICULTURA E ABASTECIMENTO DO MUNICIPIO DE JUAZEIRO', 1122),
    ('PREFEITURA MUNICIPAL DE JUAZEIRO DO NORTE',
     'Secretaria Municipal de Desenvolvimento Econômico e Inovação',
     'SECRETARIA MUNICIPAL DE DESENVOLVIMENTO ECONOMICO E INONOVACAO DO MUNICIPIO DE JUAZEIRO',
     1122),
    ('PREFEITURA MUNICIPAL DE JUAZEIRO DO NORTE',
     'Secretaria Municipal de Esporte e Juventude',
     'SECRETARIA DE ESPORTE E JUVENTUDE DO MUNICIPIO DO JUAZEIRO', 1122),
    ('PREFEITURA MUNICIPAL DE JUAZEIRO DO NORTE',
     'Secretaria Municipal de Seguranca Pública e Cidadania',
     'SECRETARIA DE SEGURANÇA PÚBLICA E CIDADANIA DO MUNICIPIO DO JUAZEIRO', 1122),
    ('PREFEITURA MUNICIPAL DE JUAZEIRO DO NORTE',
     'Secretaria Municipal de Desenvolvimento Social e Trabalho',
     'SECRETARIA DE DESENVOL SOCIAL E TRABALHO DO JUAZEIRO DO NORTE', 1122),
    ('PREFEITURA MUNICIPAL DE JUAZEIRO DO NORTE',
     'Secretaria Municipal de Meio Ambiente e Serviços Públicos',
     'MEIO AMBIENTE - JUAZEIRO', 1115),
    ('PREFEITURA MUNICIPAL DE JUAZEIRO DO NORTE',
     'Secretaria Municipal de Turismo e Romaria',
     'SECRETARIA DE TURISMO E ROMARIA DO MUNUCIPIO DE JUAZEIRO DO NORTE', 1122),
    ('PREFEITURA MUNICIPAL DE JUAZEIRO DO NORTE',
     'Secretaria Municipal de Administração',
     'SECREATARIA DE ADMINISTRAÇÃO DO MUNICIPIO DE JUAZEIRO DO NORTE', 1122),
    ('PREFEITURA MUNICIPAL DE JUAZEIRO DO NORTE',
     'Secretaria Municipal de Cultura',
     'SECRETARIA DE CULTURA DO MUNICIPIO DE JUAZEIRO DO NORTE', 1122),
    ('PREFEITURA MUNICIPAL DE JUAZEIRO DO NORTE',
     'Secretaria Municipal de Finanças',
     'SECRETARIA DE FINANÇAS DO MUNICIPIO DE JUAZEIRO DO NORTE', 1122),
    ('PREFEITURA MUNICIPAL DE JUAZEIRO DO NORTE',
     'Secretaria Municipal de Infraestrutura',
     'SECRETARIA DE INFRAESTRUTURA DO MUNICÍPIO DE JUAZEIRO DO NORTE', 1122),
    ('PREFEITURA MUNICIPAL DE JUAZEIRO DO NORTE',
     'Secretaria Municipal de Saúde',
     'SECRETARIA DE SAÚDE DO MUNICIPIO DE JUAZEIRO DO NORTE', 1122),
    # CRATO — Administração e Previcrato estão na org 1115.
    ('PREFEITURA MUNICIPAL DO CRATO',
     'PRFEITURA MUNICIPAL DE CRATO - SECRETARIA MUNICIPAL DO TRAB E DESNV. SOCIAL',
     'SECRETARIA MUNICIPAL DO TRABALHO E DESENV SOCIAL DO CRATO', 1122),
    ('PREFEITURA MUNICIPAL DO CRATO',
     'PRFEITURA MUNICIPAL DE CRATO - SECRETARIA MUNICIPAL DO TRAB E DESENV. SOCIAL',
     'SECRETARIA MUNICIPAL DO TRABALHO E DESENV SOCIAL DO CRATO', 1122),
    ('PREFEITURA MUNICIPAL DO CRATO', 'FINANÇAS E PLANEJAMENTO',
     'SECRETARIA DE FINANÇAS E PLANEJAMENTO DO MUNICIPIO DO CRATO', 1122),
    ('PREFEITURA MUNICIPAL DO CRATO', 'GABINETE DO PREFEITO',
     'GABINETE DO PREFEITO DO MUNICIPIO DO CRATO', 1122),
    ('PREFEITURA MUNICIPAL DO CRATO', 'CONTROLADORIA E OUVIDORIA GERAL',
     'CONTROLADORIA E OUVIDORIA GERAL DO MUNICIPIO DE CRATO', 1122),
    ('PREFEITURA MUNICIPAL DO CRATO', 'CONTROLADORIA E OUVIDORIA',
     'CONTROLADORIA E OUVIDORIA GERAL DO MUNICIPIO DE CRATO', 1122),
    ('PREFEITURA MUNICIPAL DO CRATO',
     'SECRETARIA MUNICIPAL DE DESENVOLVIMENTO ECONÔMICO, TURISMO E TRABALHO',
     'SECRETARIA MUNICIPAL DE DESENV ECONÔMICO, TURISMO E TRABALHO DO CRATO', 1122),
    ('PREFEITURA MUNICIPAL DO CRATO', 'SECRETARIA MUNICIPAL DO TRAB E DESENV. SOCIAL',
     'SECRETARIA MUNICIPAL DO TRABALHO E DESENV SOCIAL DO CRATO', 1122),
    ('PREFEITURA MUNICIPAL DO CRATO', 'SECRETARIA MUNICIPAL DE INFRAESTRUTURA',
     'SECRETARIA DE INFRA ESTRUTURA DO MUNICIPIO DE CRATO', 1122),
    ('PREFEITURA MUNICIPAL DO CRATO', 'SECRETARIA DE SEGURANÇA PÚBLICA',
     'SECRETARIA DE SEGURANÇA PUBLICA MUNICIPIO DE CRATO', 1122),
    ('PREFEITURA MUNICIPAL DO CRATO',
     'SECRETARIA DE DESENVOLVIMENTO AGRÁRIO E RECURSOS HÍDRICOS',
     'SECRETARIA DE DESENVOLVIMENTO AGROPECUARIO E RECURSOS HIDRICOS MUNICIPIO DE CRATO',
     1122),
    ('PREFEITURA MUNICIPAL DO CRATO', 'SECRETARIA MUNICIPAL DE ADMINISTRAÇÃO',
     'SEC. DE ADMINISTRACAO - CRATO', 1115),
    ('PREFEITURA MUNICIPAL DO CRATO', 'SECRETARIA DE SERVIÇOS PÚBLICOS',
     'SECRETARIA MUNICIPAL DE SERVICOS PUBLICOS DO MUNICIPIO DE CRATO', 1122),
    ('PREFEITURA MUNICIPAL DO CRATO', 'SECRETARIA MUNICIPAL DE CULTURA',
     'SECRETARIA MUNICIPAL DE CULTURA DO MUNICIPIO DE CRATO', 1122),
    ('PREFEITURA MUNICIPAL DO CRATO', 'SECRETARIA MUNICIPAL DE SAÚDE',
     'SECRETARIA DE SAÚDE MUNICIPIO DE CRATO', 1122),
    ('PREFEITURA MUNICIPAL DO CRATO', 'SECRETARIA DE SAÚDE',
     'SECRETARIA DE SAÚDE MUNICIPIO DE CRATO', 1122),
    ('PREFEITURA MUNICIPAL DO CRATO',
     'SECRETARIA DE DESENVOLVIMENTO ECONÔMICO, TURISMO E TRABALHO',
     'SECRETARIA MUNICIPAL DE DESENV ECONÔMICO, TURISMO E TRABALHO DO CRATO', 1122),
    ('PREFEITURA MUNICIPAL DO CRATO', 'SECRETARIA MUNICIPAL DE URBANISMO E MEIO AMBIENTE',
     'SECRETARIA DE URBANISMO E MEIO AMBIENTE DE CRATO', 1122),
    ('PREFEITURA MUNICIPAL DO CRATO', 'SECRETARIA DE DESENVOLVIMENTO SOCIAL',
     'SECRETARIA DE DESENVOLVIMENTO SOCIAL DO MUNICIPIO DO CRATO', 1122),
    ('PREFEITURA MUNICIPAL DO CRATO', 'PROCURADORIA GERAL DO MUNICÍPIO',
     'PROCURADORIA GERAL DO MUNICÍPIO DE CRATO', 1122),
    ('PREFEITURA MUNICIPAL DO CRATO',
     'GABINETE DO VICE-PREFEITO (ESCOLA DE GESTÃO PÚBLICA MUNICIPAL - EGPM)',
     'GABINETE DO VICE PREFEITO MUNICIPIO DE CRATO', 1122),
    ('PREFEITURA MUNICIPAL DO CRATO', 'SECRETARIA MUNICIPAL DE EDUCAÇÃO',
     'SECRETARIA MUNICIPAL DE EDUCACAO DO MUNICIPIO DE CRATO', 1122),
    ('PREFEITURA MUNICIPAL DO CRATO', 'SECRETARIA DE ESPORTE E JUVENTUDE',
     'SECRETARIA MUNICIPAL DE ESPORTE E JUVENTUDE DO MUNICIPIO DO CRATO', 1122),
    ('PREFEITURA MUNICIPAL DO CRATO',
     'FUNDO MUNICIPAL DE PREVIDÊNCIA SOCIAL DOS SERVIDORES DO MUNICÍPIO DO CRATO - PREVICRATO - CNPJ Nº 07.587.975/0001-07 - END: Largo Julio Saraiva, S/N, Centro, Crato /CE',
     'PREVICRATO - CRATO', 1115),
    # TAUÁ — fichas "PLANILHA - TAUÁ (DR)" (docs/contratos/Moreia). O cadastro
    # canônico de Tauá é da ALUCOM (raiz 157); a MOREIA não tem árvore própria.
    # As secretarias viram customers 1363/1467-1481 ou endereços da raiz 157
    # (por isso algumas apontam para a própria prefeitura).
    ('PREFEITURA MUNICIPAL DE TAUÁ', 'Autarquia Municipal de Trânsito',
     'P M DE TAUA - AUTARQUIA MUNICIPAL DE TRANSITO - AMT', 1115),
    ('PREFEITURA MUNICIPAL DE TAUÁ',
     'Controladoria, Transparência e Integridade Pública',
     'P M DE TAUA - CONTROLADORIA, TRANSP E INTEGRIDADE PUBLICA', 1115),
    ('PREFEITURA MUNICIPAL DE TAUÁ', 'FUNDO MUNICIPAL DO MEIO AMBIENTE -',
     'PREFEITURA MUNICIPAL DE TAUA', 1115),
    ('PREFEITURA MUNICIPAL DE TAUÁ',
     'Fundação De Desenvolvimento Econômico e Fomento As Atividades',
     'P M DE TAUA - FUND DESENV ECONOMICO E FOMENTO DE ATIV PROD LOCAIS', 1115),
    ('PREFEITURA MUNICIPAL DE TAUÁ', 'GABINETE DA PREFEITA',
     'P M DE TAUA - GABINETE', 1115),
    ('PREFEITURA MUNICIPAL DE TAUÁ', 'PROCURADORIA GERAL DO MUNICÍPIO',
     'P M DE TAUA - PROCURADORIA', 1115),
    ('PREFEITURA MUNICIPAL DE TAUÁ',
     'SECRETARIA DE DIREITOS HUMANOS,CIDADANIA E DIVERSIDADE DE TAUÁ-CE - SDHCD',
     'PREFEITURA MUNICIPAL DE TAUA', 1115),
    # Sem este de/para o genérico cai no global e resolve para a Secretaria de
    # Educação de Aracoiaba (2455/1122), município errado.
    ('PREFEITURA MUNICIPAL DE TAUÁ', 'SECRETARIA DE EDUCAÇÃO',
     'P M DE  TAUÁ / SECRETARIA DE EDUCAÇÃO', 1115),
    ('PREFEITURA MUNICIPAL DE TAUÁ', 'SECRETARIA DE ESPORTES',
     'P M DE TAUA - SECRETARIA DE ESPORTE', 1115),
    ('PREFEITURA MUNICIPAL DE TAUÁ', 'SECRETARIA DE ORÇAMENTO E FINANÇAS',
     'PREFEITURA MUNICIPAL DE TAUA', 1115),
    ('PREFEITURA MUNICIPAL DE TAUÁ',
     'SECRETARIA DE ORÇAMENTO E FINANÇAS- SEFIN',
     'PREFEITURA MUNICIPAL DE TAUA', 1115),
    ('PREFEITURA MUNICIPAL DE TAUÁ',
     'SECRETARIA DE PLANEJAMENTO, PESQUISA E ESTATÍSTICA',
     'P M DE TAUA - SECRETARIA DE PLANEJAMENTO', 1115),
    ('PREFEITURA MUNICIPAL DE TAUÁ',
     'SECRETARIA DE PROTEÇÃO SOCIAL, CIDADANIA E DIREITOS HUMANOS',
     'PREFEITURA MUNICIPAL DE TAUA', 1115),
    ('PREFEITURA MUNICIPAL DE TAUÁ',
     'SECRETARIA DO TRABALHO, DESENVOLVIMENTO ECONÔMICO, CIÊNTIFICO, TECNOLÓGICO E EMPREENDEDORISMO',
     'P M DE TAUA - SECRETARIA DO TRABALHO , DESENVOLVIMENTO ECONOMICO, TECNOLOGICO,CI',
     1115),
    ('PREFEITURA MUNICIPAL DE TAUÁ',
     'SECRETARIA MUNICIPAL DE GOVERNO DO MUNICÍPIO DE TAUÁ/CE - SEGOV',
     'PREFEITURA MUNICIPAL DE TAUA', 1115),
    ('PREFEITURA MUNICIPAL DE TAUÁ',
     'SERVIÇO AUTÔNOMO DE SANEAMENTO AMBIENTAL RURAL',
     'PREFEITURA MUNICIPAL DE TAUA', 1115),
    ('PREFEITURA MUNICIPAL DE TAUÁ',
     'Secretaria de Cultura, Turismo e Lazer',
     'P M DE TAUA - SECRETARIA DE CULTURA, TURISMO E LAZER', 1115),
    ('PREFEITURA MUNICIPAL DE TAUÁ',
     'Secretaria de Desenvolvimento Rural, Recursos Hídricos, Meio Ambiente e Sustentabilidade',
     'P M DE TAUA - SECRETARIA DE DESENVOVIMENTO RURAL, RECURSOS HIDRICOS, MEIO AMBIEN',
     1115),
    ('PREFEITURA MUNICIPAL DE TAUÁ', 'Secretaria de Esporte',
     'P M DE TAUA - SECRETARIA DE ESPORTE', 1115),
    ('PREFEITURA MUNICIPAL DE TAUÁ',
     'Secretaria de Gestão Organizativa e de Pessoas',
     'P M DE TAUA - SECRETARIA DE GESTAO ORGANIZATIVA E DE PESSOAS', 1115),
    ('PREFEITURA MUNICIPAL DE TAUÁ',
     'Secretaria de Infraestrutura, Conservação e Serviços Públicos',
     'P M DE TAUA - SECRETARIA DE INFRA ESTRUTURA', 1115),
    ('PREFEITURA MUNICIPAL DE TAUÁ',
     'Secretaria de Políticas da Mulher, Juventude, Idoso, Drogas e Família',
     'P M DE TAUA - SECRETARIA DE POLITICAS DA MULHER, JUVENTUDE, IDOSO,DROGAS E FAMIL',
     1115),
    ('PREFEITURA MUNICIPAL DE TAUÁ', 'Secretaria de Segurança Cidadã',
     'P M DE TAUA - SECRETARIA DE SEGURANCA CIDADA', 1115),
    ('PREFEITURA MUNICIPAL DE TAUÁ',
     'Secretaria do Trabalho, Desenvolvimento Econômico, Tecnológico, Científico e Empreendedorismo',
     'P M DE TAUA - SECRETARIA DO TRABALHO , DESENVOLVIMENTO ECONOMICO, TECNOLOGICO,CI',
     1115),
    # MONSENHOR TABOSA — fichas "PLANILHA - ... (DR)". Só Planejamento e Saúde
    # têm filho próprio; as demais apontam para a raiz 142.
    ('PREFEITURA MUNICIPAL DE MONSENHOR TABOSA',
     'O Município de Monsenhor Tabosa-CE por intermédio do(a) Secretaria Municipal de Desenvolvimento e Assistência Social',
     'PREFEITURA MUNICIPAL DE MONSENHOR TABOSA', 1122),
    ('PREFEITURA MUNICIPAL DE MONSENHOR TABOSA',
     'O Município de Monsenhor Tabosa-CE por intermédio do(a) Secretaria Municipal de Infraestrutura e Desenvolvimento Urbano',
     'PREFEITURA MUNICIPAL DE MONSENHOR TABOSA', 1122),
    ('PREFEITURA MUNICIPAL DE MONSENHOR TABOSA',
     'O Município de Monsenhor Tabosa-CE por intermédio do(a) Secretaria Municipal de Meio Ambiente',
     'PREFEITURA MUNICIPAL DE MONSENHOR TABOSA', 1122),
    ('PREFEITURA MUNICIPAL DE MONSENHOR TABOSA',
     'O Município de Monsenhor Tabosa-CE por intermédio do(a) Secretaria Municipal de Planejamento, Administração e Finanças',
     'SECRETARIA DE ADMINISTRAÇÃO E FINANÇAS MUNICIPIO MONSENHOR TABOSA', 1122),
    ('PREFEITURA MUNICIPAL DE MONSENHOR TABOSA',
     'O Município de Monsenhor Tabosa-CE por intermédio do(a) Secretaria Municipal de Saúde',
     'SECRETARIA DE SAÚDE DO M DE MONSENHOR TABOSA', 1122),
    ('PREFEITURA MUNICIPAL DE MONSENHOR TABOSA',
     'O Município de Monsenhor Tabosa-CE por intermédio do(a) Secretaria Municipal de Segurança Pública e Mobilidade Urbana',
     'PREFEITURA MUNICIPAL DE MONSENHOR TABOSA', 1122),
    ('PREFEITURA MUNICIPAL DE MONSENHOR TABOSA',
     'O Município de Monsenhor Tabosa-CE por intermédio do(a) Secretaria de Desenvolvimento Econômico, Agricultura e Abastecimento',
     'PREFEITURA MUNICIPAL DE MONSENHOR TABOSA', 1122),
    # QUIXADÁ — o destinatário é o Gabinete do Prefeito (filho 2768).
    ('PREFEITURA MUNICIPAL DE QUIXADÁ',
     'A PREFEITURA MUNICIPAL DE QUIXADÁ por intermédio do Gabinete do Prefeito',
     'GABINETE DO PREFEITO DO MUNICIPIO DE QUIXADA', 1122),
    # SOBRAL — o destinatário é a Secretaria de Infraestrutura (filho 2833).
    ('PREFEITURA MUNICIPAL DE SOBRAL', 'SECRETARIA DA INFRAESTRUTURA',
     'SECRETARIA DE INFRA ESTRUTURA DO MUNICIPIO DE SOBRAL', 1122),
    # MOREIA — lote corrigido de 03/12/2026: a extração passou a usar o órgão
    # real como destinatário (em vez de "O Município de X"). Os alvos repetem
    # o de/para dos aliases longos que existiam antes; onde o cadastro local
    # não tem filho próprio, aponta para a raiz do município.
    ('PREFEITURA MUNICIPAL DE QUIXADÁ', 'Gabinete do Prefeito',
     'GABINETE DO PREFEITO DO MUNICIPIO DE QUIXADA', 1115),
    ('PREFEITURA MUNICIPAL DE CAUCAIA',
     'AUTARQUIA MUNICIPAL DE TRÂNSITO DE CAUCAIA',
     'PREFEITURA MUNICIPAL DE CAUCAIA', 1115),
    ('PREFEITURA MUNICIPAL DE CAUCAIA',
     'SECRETARIA DE SEGURANÇA PÚBLICA DE CAUCAIA',
     'P M DE CAUCAIA - SEC DE   SEGURANÇA PUBLICA - DEFESA CIVIL', 1115),
    ('PREFEITURA MUNICIPAL DE CAUCAIA',
     'SECRETARIA DE DESENVOLVIMENTO SOCIAL DE CAUCAIA',
     'PREFEITURA MUNICIPAL DE CAUCAIA', 1115),
    ('PREFEITURA MUNICIPAL DE CAUCAIA', 'PROCURADORIA GERAL DE CAUCAIA',
     'PREFEITURA MUNICIPAL DE CAUCAIA', 1115),
    ('PREFEITURA MUNICIPAL DE MONSENHOR TABOSA',
     'Secretaria Municipal de Saúde',
     'SECRETARIA DE SAÚDE DO M DE MONSENHOR TABOSA', 1115),
    ('PREFEITURA MUNICIPAL DE MONSENHOR TABOSA',
     'Secretaria Municipal de Planejamento, Administração e Finanças',
     'SECRETARIA DE ADMINISTRAÇÃO E FINANÇAS MUNICIPIO MONSENHOR TABOSA',
     1115),
    ('PREFEITURA MUNICIPAL DE MONSENHOR TABOSA',
     'Secretaria de Desenvolvimento Econômico, Agricultura e Abastecimento',
     'PREFEITURA MUNICIPAL DE MONSENHOR TABOSA', 1115),
    ('PREFEITURA MUNICIPAL DE MONSENHOR TABOSA',
     'Secretaria Municipal de Segurança Pública e Mobilidade Urbana',
     'PREFEITURA MUNICIPAL DE MONSENHOR TABOSA', 1115),
    ('PREFEITURA MUNICIPAL DE MONSENHOR TABOSA',
     'Secretaria Municipal de Meio Ambiente',
     'PREFEITURA MUNICIPAL DE MONSENHOR TABOSA', 1115),
    ('PREFEITURA MUNICIPAL DE MONSENHOR TABOSA',
     'Secretaria Municipal de Desenvolvimento e Assistência Social',
     'PREFEITURA MUNICIPAL DE MONSENHOR TABOSA', 1115),
    ('PREFEITURA MUNICIPAL DE MONSENHOR TABOSA',
     'Secretaria Municipal de Infraestrutura e Desenvolvimento Urbano',
     'PREFEITURA MUNICIPAL DE MONSENHOR TABOSA', 1115),
    ('PREFEITURA MUNICIPAL DE BARBALHA',
     'Secretaria Municipal de Assistência Social (Conselho Tutelar) de Barbalha',
     'SECRETARIA DE DESENV. SOCIAL DO MUN. DE BARBALHA', 1122),
]

DE_PARA_CLIENTES_POR_CONTRATANTE = {
    (chave_alias(contratante), chave_alias(alias)): (alias_alvo, org_alvo)
    for contratante, alias, alias_alvo, org_alvo
    in _DE_PARA_CLIENTES_POR_CONTRATANTE_BRUTO
}


def nome_arquivo(number, contract_id=None, duplicado=False) -> str:
    """Nome determinístico do arquivo de um contrato."""
    base = re.sub(r'[\\/:*?"<>|\s]+', '-', str(number or '').strip())
    base = re.sub(r'-{2,}', '-', base).strip('-.')
    if not base:
        base = 'SEM-NUMERO'
    if duplicado and contract_id is not None:
        base = f'{base}__id{contract_id}'
    return f'{base}.json'


def ler_data(valor, campo, erros, obrigatorio=False):
    if valor in (None, ''):
        if obrigatorio:
            erros.append(f'{campo}: data obrigatória ausente')
        return None
    if isinstance(valor, datetime):
        return valor.date()
    if isinstance(valor, date):
        return valor
    try:
        return date.fromisoformat(str(valor)[:10])
    except ValueError:
        erros.append(f'{campo}: data inválida {valor!r} (esperado YYYY-MM-DD)')
        return None


def ler_inteiro(valor, campo, erros, minimo=None):
    if valor in (None, ''):
        erros.append(f'{campo}: inteiro obrigatório ausente')
        return None
    try:
        numero = int(valor)
    except (TypeError, ValueError):
        erros.append(f'{campo}: inteiro inválido {valor!r}')
        return None
    if minimo is not None and numero < minimo:
        erros.append(f'{campo}: valor {numero} abaixo do mínimo {minimo}')
    return numero


def ler_decimal(valor, campo, erros, minimo=None):
    if valor in (None, ''):
        erros.append(f'{campo}: número obrigatório ausente')
        return None
    try:
        numero = Decimal(str(valor))
    except (InvalidOperation, TypeError, ValueError):
        erros.append(f'{campo}: número inválido {valor!r}')
        return None
    if minimo is not None and numero < Decimal(str(minimo)):
        erros.append(f'{campo}: valor {numero} abaixo do mínimo {minimo}')
    return numero


def ler_json(caminho: Path):
    with caminho.open(encoding='utf-8') as arquivo:
        return json.load(arquivo)


def escrever_json(caminho: Path, dados) -> None:
    caminho.parent.mkdir(parents=True, exist_ok=True)
    texto = json.dumps(dados, ensure_ascii=False, indent=2)
    with caminho.open('w', encoding='utf-8', newline='\n') as arquivo:
        arquivo.write(texto + '\n')
