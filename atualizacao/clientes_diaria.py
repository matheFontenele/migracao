"""Sincronização diária de clientes do legado para ``addresses``.

O refatorado modela cada cliente-folha do legado como uma linha de
``addresses`` (``addressable_type='customer'``,
``legacy_customer_id=<aluguel_clientes.id>``); ``customers`` é o cadastro do
órgão (prefeitura/secretaria). Sem a linha de ``addresses`` a diária de
movimentos não encontrava o destinatário e pulava o movimento em silêncio.

Este módulo cria/atualiza essas linhas a partir do watermark de
``aluguel_clientes`` (``legacy_sync_state``), reaproveitando o cadastro de
``customers`` existente e só criando um novo quando nenhum casar. Somente
leitura no legado; escrita apenas no banco novo.
"""
from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import text

from cadastros.clientes.migracao_cliente import formatar_cep, texto_legado
from cadastros.clientes.endereco_uf import normalizar_uf
from cadastros.clientes.endereco_cidade import resolver_cidade
from utils.mapeador import descobrir_id_organizacao
from utils.sanetizador import limpar_cnpj, normalizar_para_match
from utils.nomes_clientes import mesmo_cadastro, tokens_entidade, TOKENS_NEUTROS

from .estado import carregar_estado, gravar_estado

# Colunas lidas do legado (join com setor/departamento para casar o cadastro).
_COLUNAS_LEGADO = """
    c.id, c.nome_razao_social, c.cpf_cnpj, c.cgc, c.cep, c.endereco,
    c.bairro, c.cidade, c.estado, c.telefone, c.celular, c.setor_id,
    c.orgao_id, c.created_at, c.updated_at, c.deleted_at,
    s.nome AS setor_nome, d.nome AS departamento_nome
"""

def _texto_tempo(valor, fallback: datetime) -> str:
    """Timestamp legado em texto; ausente usa ``fallback``."""
    if valor is None:
        return fallback.strftime("%Y-%m-%d %H:%M:%S")
    if hasattr(valor, "strftime"):
        return valor.strftime("%Y-%m-%d %H:%M:%S")
    return str(valor)

def _como_data(valor) -> date | None:
    if valor is None:
        return None
    if isinstance(valor, datetime):
        return valor.date()
    if isinstance(valor, date):
        return valor
    try:
        return date.fromisoformat(str(valor)[:10])
    except ValueError:
        return None

def _nao_anterior(valor, dia: date | None) -> bool:
    """``valor`` é do dia ou posterior a ``dia`` (falso se ausente ou sem dia)."""
    if dia is None:
        return False
    convertido = _como_data(valor)
    return convertido is not None and convertido >= dia

def _jaccard(nome_a, nome_b) -> float:
    tokens_a = {t for t in tokens_entidade(nome_a) if t not in TOKENS_NEUTROS}
    tokens_b = {t for t in tokens_entidade(nome_b) if t not in TOKENS_NEUTROS}
    uniao = tokens_a | tokens_b
    if not uniao:
        return 0.0
    return len(tokens_a & tokens_b) / len(uniao)

def _melhor_customer(alvo, clientes: list[dict]) -> dict | None:
    """Melhor ``customers`` para ``alvo``.

    Prioriza ``mesmo_cadastro``; sem casamento exato cai para igualdade dos
    nomes normalizados. Empate é desfeito pelo maior Jaccard de tokens.
    """
    if not alvo or not str(alvo).strip():
        return None
    exatos = [c for c in clientes if mesmo_cadastro(alvo, c["name"])]
    if exatos:
        candidatos = exatos
    else:
        alvo_norm = normalizar_para_match(alvo)
        candidatos = [
            c for c in clientes
            if alvo_norm and normalizar_para_match(c["name"]) == alvo_norm
        ]
    if not candidatos:
        return None
    if len(candidatos) == 1:
        return candidatos[0]
    return max(candidatos, key=lambda c: _jaccard(alvo, c["name"]))

def _criar_customer(conn, linha) -> int:
    """Cria o ``customers`` do cliente-folha e devolve o novo id."""
    nome = linha["nome_razao_social"]
    agora = datetime.now()
    resultado = conn.execute(text("""
        INSERT INTO customers
            (alias, name, cpf_cnpj, organization_id, parent_id,
             created_at, updated_at)
        VALUES (:alias, :name, :cpf, :org, NULL, :criado, :atualizado)
    """), {
        "alias": nome,
        "name": nome,
        "cpf": limpar_cnpj(linha["cpf_cnpj"] or linha["cgc"]),
        "org": descobrir_id_organizacao(linha["orgao_id"]),
        "criado": _texto_tempo(linha["created_at"], agora),
        "atualizado": _texto_tempo(linha["updated_at"], agora),
    })
    return int(resultado.lastrowid)

def _resolver_target(engine_legado, conn, linha, mapa, clientes) -> tuple[int, bool]:
    """Id de ``customers`` para o endereço e se um customer foi criado."""
    # (a) irmão do mesmo setor já mapeado (endereço reaproveitado).
    setor_id = linha["setor_id"]
    if setor_id is not None:
        with engine_legado.connect() as legado:
            irmaos = [
                int(r[0]) for r in legado.execute(text(
                    "SELECT id FROM aluguel_clientes WHERE setor_id = :setor"
                ), {"setor": int(setor_id)}).all()
            ]
        enderecos = {mapa[i][0] for i in irmaos if i in mapa}
        if len(enderecos) == 1:
            return enderecos.pop(), False

    # (b) prefeitura: casa o departamento para descobrir a organização.
    org = None
    prefeitura = _melhor_customer(linha["departamento_nome"], clientes)
    if prefeitura:
        org = prefeitura["organization_id"]

    # (c) secretaria dentro da organização da prefeitura.
    pool = [c for c in clientes
            if org is None or c["organization_id"] == org]
    secretaria = _melhor_customer(linha["setor_nome"], pool)
    if secretaria:
        return int(secretaria["id"]), False

    # (d) melhor nome do próprio cliente; senão cria um customer novo.
    direto = _melhor_customer(linha["nome_razao_social"], clientes)
    if direto:
        return int(direto["id"]), False
    return _criar_customer(conn, linha), True

def _inserir_address(conn, linha, target: int) -> None:
    nome = str(linha["nome_razao_social"] or "")
    agora = datetime.now()
    conn.execute(text("""
        INSERT INTO addresses
            (addressable_type, addressable_id, alias, zip, street, number,
             city, state, country, legacy_customer_id, created_at, updated_at)
        VALUES
            ('customer', :addressable_id, :alias, :zip, :street, 'S/N',
             :city, :state, 'Brasil', :legacy_id, :criado, :atualizado)
    """), {
        "addressable_id": int(target),
        "alias": nome[:255],
        "zip": formatar_cep(linha["cep"]),
        "street": texto_legado(linha["endereco"]),
        "city": resolver_cidade(linha["cidade"], linha["departamento_nome"]),
        "state": normalizar_uf(linha["estado"], linha["cidade"]),
        "legacy_id": int(linha["id"]),
        "criado": _texto_tempo(linha["created_at"], agora),
        "atualizado": _texto_tempo(linha["updated_at"], agora),
    })

def aplicar(engine_new, engine_legado, dia: date | None) -> dict:
    """Sincroniza ``aluguel_clientes`` (novos/alterados/excluídos) para ``addresses``."""
    estado = carregar_estado(engine_new)
    ultimo_id = int((estado.get("aluguel_clientes") or {}).get("ultimo_id") or 0)

    filtro = "WHERE c.id > :ultimo_id"
    parametros = {"ultimo_id": ultimo_id}
    if dia is not None:
        filtro = ("WHERE (c.id > :ultimo_id OR c.updated_at >= :dia "
                  "OR c.deleted_at >= :dia)")
        parametros["dia"] = dia

    with engine_legado.connect() as legado:
        candidatos = legado.execute(text(f"""
            SELECT {_COLUNAS_LEGADO}
            FROM aluguel_clientes c
            LEFT JOIN aluguel_setor s ON s.id = c.setor_id
            LEFT JOIN aluguel_departamento d ON d.id = s.departamento_id
            {filtro}
        """), parametros).mappings().all()

    with engine_new.connect() as conn:
        mapa = {
            int(r["legacy_customer_id"]): (
                int(r["addressable_id"]), int(r["address_id"]),
                r["deleted_at"])
            for r in conn.execute(text("""
                SELECT legacy_customer_id, addressable_id, id AS address_id,
                       deleted_at
                FROM addresses
                WHERE legacy_customer_id IS NOT NULL
            """)).mappings().all()
        }
        clientes = [
            {"id": int(r["id"]), "name": r["name"],
             "organization_id": r["organization_id"]}
            for r in conn.execute(text("""
                SELECT id, name, organization_id FROM customers
                WHERE deleted_at IS NULL
            """)).mappings().all()
        ]

    novos = criados_customer = alterados = excluidos = 0
    with engine_new.begin() as conn:
        for linha in candidatos:
            leg_id = int(linha["id"])
            mapeado = mapa.get(leg_id)

            if _nao_anterior(linha["deleted_at"], dia):
                if mapeado and mapeado[2] is None:
                    conn.execute(text("""
                        UPDATE addresses SET deleted_at = :d
                        WHERE id = :address_id AND deleted_at IS NULL
                    """), {"d": _texto_tempo(linha["deleted_at"], datetime.now()),
                           "address_id": mapeado[1]})
                    excluidos += 1
                continue

            if mapeado is None and linha["deleted_at"] is None \
                    and leg_id > ultimo_id:
                target, criado = _resolver_target(
                    engine_legado, conn, linha, mapa, clientes)
                _inserir_address(conn, linha, target)
                mapa[leg_id] = (target, 0, None)
                novos += 1
                criados_customer += int(criado)
                continue

            if mapeado and mapeado[2] is None \
                    and _nao_anterior(linha["updated_at"], dia):
                nome = str(linha["nome_razao_social"] or "")
                conn.execute(text("""
                    UPDATE addresses
                    SET alias = :alias, zip = :zip, street = :street,
                        city = :city, state = :state, updated_at = :atualizado
                    WHERE id = :address_id
                """), {
                    "alias": nome[:255],
                    "zip": formatar_cep(linha["cep"]),
                    "street": texto_legado(linha["endereco"]),
                    "city": resolver_cidade(linha["cidade"],
                                            linha["departamento_nome"]),
                    "state": normalizar_uf(linha["estado"], linha["cidade"]),
                    "atualizado": _texto_tempo(linha["updated_at"],
                                               datetime.now()),
                    "address_id": mapeado[1],
                })
                alterados += 1

    with engine_legado.connect() as legado:
        atual = legado.execute(text(
            "SELECT MAX(id) AS ultimo_id, MAX(updated_at) AS ultimo_upd "
            "FROM aluguel_clientes"
        )).mappings().first()
    gravar_estado(engine_new, "aluguel_clientes",
                  int(atual["ultimo_id"] or 0), atual["ultimo_upd"])

    return {"novos": novos, "criados_customer": criados_customer,
            "alterados": alterados, "excluidos": excluidos}
