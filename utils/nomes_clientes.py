"""Equivalência de nomes de clientes entre legado e refatorado.

O legado mantém um cadastro por organização e frequentemente abrevia o mesmo
órgão ("SEC. DE SAUDE - QUIXADA" x "SECRETARIA DE SAUDE DO MUNICIPIO DE
QUIXADA"). A migração de clientes usa esta regra para não criar customers
duplicados e a importação de contratos usa a mesma regra para achar o
customer cujo nome foi consolidado.
"""

import re
import unicodedata
from collections import Counter
from functools import lru_cache

# Palavras que não distinguem um cadastro de outro.
TOKENS_NEUTROS = frozenset({
    "DE", "DA", "DO", "DAS", "DOS", "E",
    "MUNICIPAL", "MUNICIPIO", "PREFEITURA", "SECRETARIA",
})

SINONIMOS_TOKENS = {
    "M": "MUNICIPIO", "MUN": "MUNICIPIO",
    "PREF": "PREFEITURA", "SEC": "SECRETARIA",
}


@lru_cache(maxsize=50000)
def tokens_entidade(nome):
    """Multiconjunto de palavras do nome, com abreviações expandidas."""
    texto = unicodedata.normalize("NFKD", str(nome or ""))
    texto = texto.encode("ascii", "ignore").decode("utf8").upper()
    texto = re.sub(r"[\(\-\s]*\b(RESERVA|RESERVADO)\b[\)\s]*", " ", texto)
    tokens = [token for token in re.split(r"[^A-Z0-9]+", texto) if token]
    return Counter(SINONIMOS_TOKENS.get(token, token) for token in tokens)


def mesmo_cadastro(nome_a, nome_b) -> bool:
    """Dois nomes representam o mesmo cadastro?

    Aceita diferenças apenas em palavras neutras. Uma UF de duas letras só é
    aceita de um dos lados: ``... DE CAMOCIM-CE`` é o mesmo cliente que
    ``... DE CAMOCIM``, mas ``IBRAM ... /ES`` x ``IBRAM ... /PE`` são
    escritórios diferentes.
    """
    tokens_a = tokens_entidade(nome_a)
    tokens_b = tokens_entidade(nome_b)
    if tokens_a == tokens_b:
        return True
    sobra_a = set(tokens_a - tokens_b) - TOKENS_NEUTROS
    sobra_b = set(tokens_b - tokens_a) - TOKENS_NEUTROS
    if not sobra_a and not sobra_b:
        return True
    if not sobra_b and sobra_a and all(
        len(token) == 2 and token.isalpha() for token in sobra_a
    ):
        return True
    if not sobra_a and sobra_b and all(
        len(token) == 2 and token.isalpha() for token in sobra_b
    ):
        return True
    return False
