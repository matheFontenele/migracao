"""Classificação das linhas do Parquet a partir das flags do gerador.

O gerador grava ``IS_EXTRA_KIT`` e ``IS_AVULSO`` como booleanos anuláveis:

* ``True``  → o usuário marcou "Sim";
* ``False`` → marcou "Não" (ou o app limpou ao preencher o item);
* ``None``  → o usuário nunca classificou (ou o arquivo é antigo e não tem a
  coluna).

A precedência é sempre flag explícita > heurística (``types.csv``/fallback).
Um mesmo Parquet pode misturar Normal, Kit e Extra: a classificação é por
linha, nunca pelo nome do arquivo.

Kit (Fase B do plano de kits): o painel passa a gravar três colunas novas —
``KIT_PARENT_CONTRACT_ITEM_ID`` (item de contrato hospedeiro), ``KIT_TYPE_ID``
(tipo do equipamento do kit) e ``KIT_STATUS``. Regras:

* kit com item hospedeiro (``KIT_PARENT_CONTRACT_ITEM_ID``; na ausência,
  ``CONTRACT_ITEM_ID``) → classe ``KIT`` **com o item preservado** (o loader usa
  o hospedeiro, não o "primeiro item do contrato");
* kit sem item hospedeiro → classe ``KIT_SEM_PAI`` (publicada como avulso e
  contabilizada no relatório; nunca rejeita o arquivo inteiro por uma linha
  ambígua);
* ``KIT`` + ``IS_AVULSO`` continua ``REJEITAR``.

Arquivos antigos não têm as colunas novas: ``novo_formato=False`` mantém a
heurística legada (kit sem contrato rejeita; kit com contrato usa o primeiro
item do contrato) para compatibilidade obrigatória.
"""
from __future__ import annotations

import pandas as pd

AVULSO = "AVULSO"
KIT = "KIT"
KIT_SEM_PAI = "KIT_SEM_PAI"
EXTRA_FALLBACK = "EXTRA_FALLBACK"
REJEITAR = "REJEITAR"

FLAGS = ("IS_EXTRA_KIT", "IS_AVULSO")

# Códigos do relatório de exceções de kit (contagem por motivo + tombos).
EXC_SEM_CONTRATO = "SEM_CONTRATO"
EXC_KIT_SEM_PAI = "KIT_SEM_PAI"
EXC_ITEM_FORA_DO_CONTRATO = "ITEM_FORA_DO_CONTRATO"
EXC_TIPO_NAO_KIT = "TIPO_NAO_KIT"

_VALORES_VERDADEIROS = {"true", "sim", "yes", "1", "t"}
_VALORES_FALSOS = {"false", "nao", "não", "no", "0", "f"}
_VALORES_AUSENTES = {"", "none", "nan", "null", "<na>"}


def flag_booleana(valor):
    """Normaliza uma flag anulável para ``True``/``False``/``None``.

    Tolera ``NaN``, ``pd.NA``, ``numpy.bool_`` e texto ("Sim"/"Não").
    """
    if valor is None:
        return None
    if isinstance(valor, bool):
        return valor
    try:
        if valor != valor:  # NaN / pd.NA
            return None
    except (TypeError, ValueError):
        pass
    if isinstance(valor, str):
        texto = valor.strip().lower()
        if texto in _VALORES_VERDADEIROS:
            return True
        if texto in _VALORES_FALSOS:
            return False
        return None
    try:
        return bool(valor)
    except (TypeError, ValueError):
        return None


def _ausente(valor):
    if valor is None:
        return True
    if isinstance(valor, str) and valor.strip().lower() in _VALORES_AUSENTES:
        return True
    try:
        if valor != valor:  # NaN / pd.NA
            return True
    except (TypeError, ValueError):
        return True
    return False


def classe_por_flags(is_extra_kit, is_avulso, contract_id, contract_item_id,
                     kit_parent_item_id=None, novo_formato=False):
    """Decide a classe comercial de uma linha do Parquet.

    Retorna ``(classe, motivo, origem)`` ou ``None`` para seguir a heurística
    legada (``types.csv`` + fallback). ``classe`` é um de ``AVULSO``,
    ``KIT``, ``KIT_SEM_PAI``, ``EXTRA_FALLBACK`` ou ``REJEITAR``.

    ``kit_parent_item_id`` é o ``KIT_PARENT_CONTRACT_ITEM_ID`` do Parquet e
    ``novo_formato`` indica se o arquivo traz as colunas novas de kit. Com
    ``novo_formato=False`` (arquivo antigo) o comportamento legado é mantido.
    """
    kit = flag_booleana(is_extra_kit)
    avulso = flag_booleana(is_avulso)
    tem_contrato = not _ausente(contract_id)
    tem_item = not _ausente(contract_item_id)
    # Hospedeiro: coluna nova quando houver; senão o item do contrato.
    tem_host = not _ausente(kit_parent_item_id) or tem_item

    # Só duas combinações são rejeitadas: as que não têm interpretação
    # defensável (o app permite marcar, mas a esteira não publica o arquivo).
    if kit is True and avulso is True:
        return REJEITAR, "CONFLITO KIT+AVULSO", "FLAG"

    if avulso is True:
        motivo = "AVULSO (FLAG IS_AVULSO)"
        if tem_contrato or tem_item:
            motivo += "; CONTRATO/ITEM IGNORADOS"
        return AVULSO, motivo, "FLAG_AVULSO"

    if kit is True:
        if novo_formato:
            # Kit sem item hospedeiro não barra o arquivo: vira KIT_SEM_PAI,
            # publicado como avulso e contabilizado no relatório de exceções.
            if tem_contrato and tem_host:
                return (KIT,
                        "KIT (FLAG IS_EXTRA_KIT); ITEM HOSPEDEIRO PRESERVADO",
                        "FLAG_KIT")
            return (KIT_SEM_PAI,
                    "KIT SEM ITEM HOSPEDEIRO"
                    + ("" if tem_contrato else " (sem contrato)"),
                    "FLAG_KIT_SEM_PAI")
        # Arquivo antigo (sem as colunas novas): heurística legada.
        if not tem_contrato:
            return REJEITAR, "CONFLITO KIT SEM CONTRATO", "FLAG"
        motivo = "KIT (FLAG IS_EXTRA_KIT)"
        if tem_item:
            motivo += "; ITEM IGNORADO"
        return KIT, motivo, "FLAG_KIT"

    if not tem_contrato:
        if avulso is False:
            return AVULSO, "AVULSO INFERIDO (flag IS_AVULSO=Não)", "SEM_CONTRATO"
        return AVULSO, "AVULSO (SEM CONTRATO)", "SEM_CONTRATO"

    if tem_item:
        return None

    if kit is False:
        return EXTRA_FALLBACK, "USUARIO MARCOU NAO E KIT", "FALLBACK"

    return None


def resolver_kit(classe, contract_id, contract_item_id, kit_parent_item_id,
                 kit_type_id, item_contrato_por_id=None, tipo_e_kit=None):
    """Valida a atribuição de kit de uma linha do Parquet (formato novo).

    Recebe a ``classe`` devolvida por :func:`classe_por_flags` e os dados do
    Parquet e devolve ``(host_item_id, kit_type_id, codigo_excecao)``:

    * sucesso → ``(item_hospedeiro, tipo_do_kit, None)``;
    * falha → ``(None, None, codigo)`` com o código em ``EXC_*``.

    O item hospedeiro precisa pertencer ao contrato informado (``item_contrato_por_id``
    mapeia ``id → {"contract_id": ...}``) e o tipo do kit precisa existir em
    ``types`` com ``is_kit = 1`` (``tipo_e_kit(id) -> bool``). Sem essas
    garantias a linha cai para avulso e entra no relatório.
    """
    if classe == KIT_SEM_PAI:
        return (None, None,
                EXC_SEM_CONTRATO if _ausente(contract_id) else EXC_KIT_SEM_PAI)
    if classe != KIT:
        return None, None, None

    host = kit_parent_item_id if not _ausente(kit_parent_item_id) else contract_item_id
    if _ausente(contract_id):
        return None, None, EXC_SEM_CONTRATO
    if _ausente(host):
        return None, None, EXC_KIT_SEM_PAI

    host = int(host)
    if item_contrato_por_id is not None:
        info = item_contrato_por_id.get(host)
        if info is None or int(info.get("contract_id", -1)) != int(contract_id):
            return None, None, EXC_ITEM_FORA_DO_CONTRATO
    if _ausente(kit_type_id):
        return None, None, EXC_TIPO_NAO_KIT
    if tipo_e_kit is not None and not tipo_e_kit(int(kit_type_id)):
        return None, None, EXC_TIPO_NAO_KIT
    return host, int(kit_type_id), None


def flags_ausentes(df):
    """Colunas de flag ausentes no DataFrame (compatibilidade com arquivo antigo)."""
    return [coluna for coluna in FLAGS if coluna not in df.columns]


def serie_booleana(serie):
    """Coluna de flags como ``boolean`` anulável, tolerando texto ("Sim"/"Não")."""
    if serie.dtype == "boolean":
        return serie
    try:
        return serie.astype("boolean")
    except (TypeError, ValueError):
        return serie.map(flag_booleana).astype("boolean")
