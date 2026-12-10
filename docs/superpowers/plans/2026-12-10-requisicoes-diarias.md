# Plano: requisições diárias (skip-existing) — 2026-12-10

Spec: `docs/superpowers/specs/2026-12-10-requisicoes-diarias-design.md`.
Alvo único: `movimentos/migracao_requisicoes_2026.py` (+ 1 teste novo).

Objetivo: rodar o importador todo dia sobre um arquivo novo; **pular** requisição
já existente (por nº `Coluna 2`, gravado em `service_orders.details`) e **criar**
só as novas, sem tocar nas regras de negócio.

Contexto para quem não viu o código:
- Arquivo: `docs/requisicoes2026.csv` (substitui `docs/requisicao2026.csv`,
  removido). Constante `ARQUIVO_FONTE` na l. 57 aponta para o nome antigo.
- `Linha.numero` (l. 942/1351) = valor da coluna `Coluna 2` (nº da requisição).
- `Cabecalho` (l. 983) é montado por `agrupar` (l. 1086) com chave
  `(cliente_id, usuario_id, organizacao, envio, data, previsao)` — **sem** `numero`.
- `Cabecalho.details` (l. 1063) contém `"Req 461: Separado / 462: Parcial"`.
- `MARCADOR = "Migração REQUISIÇÃO 2026.csv"` (l. 62).
- `main()` (l. 1953) hoje: monta cabecalhos, e se já existe **qualquer** linha
  com o marcador, recusa (gate l. 1990-1997).
- Testes: unittest puro, sem DB. Ver `test_requisicoes_numero.py`.

---

## Task 1 — Helper de extração (puro) + teste

**File:** `movimentos/migracao_requisicoes_2026.py`

Adicione perto de `detalhes_cabecalho` (l. ~1083):

```python
def numeros_do_details(details: str) -> set[str]:
    """Números de requisição (Coluna 2) gravados em `details`.

    O marcador vira `Req 461: Separado / 462: Parcial`; cada nº só repete o
    prefixo na primeira ocorrência, por isso extraímos todos os `N:` do trecho.
    """
    trecho = re.search(r"Req (.+?)(?: \| |$)", details or "")
    return set(re.findall(r"(\d+)\s*:", trecho.group(1))) if trecho else set()


def numeros_requisicoes_existentes(conn) -> set[str]:
    """Números de requisição já importados (marcador em service_orders)."""
    numeros: set[str] = set()
    for (details,) in conn.execute(text(
            "SELECT details FROM service_orders WHERE details LIKE :m"),
            {"m": f"%{MARCADOR}%"}):
        numeros.update(numeros_do_details(details))
    return numeros
```

(`re` e `text` já estão importados no topo.)

**Teste:** crie `test_requisicoes_skip_existentes.py`:

```python
import unittest

from movimentos.migracao_requisicoes_2026 import numeros_do_details


class NumerosDoDetailsTests(unittest.TestCase):
    def test_marca_vazia_sem_req(self):
        self.assertEqual(
            numeros_do_details("Migração REQUISIÇÃO 2026.csv | Ofício: 76/2026"),
            set())

    def test_numero_unico(self):
        self.assertEqual(
            numeros_do_details(
                "Migração REQUISIÇÃO 2026.csv | Req 5: sem status"),
            {"5"})

    def test_multiplos_numeros_no_mesmo_cabecalho(self):
        self.assertEqual(
            numeros_do_details(
                "Migração REQUISIÇÃO 2026.csv | Req 461: Separado / "
                "462: Parcial | Ofício: 282/2026"),
            {"461", "462"})

    def test_nao_confunde_numero_de_oficio(self):
        self.assertEqual(
            numeros_do_details(
                "Migração REQUISIÇÃO 2026.csv | Req 4: sem status | "
                "Ofício: 76/2026 | Obs: protocolo 99: ok"),
            {"4"})


if __name__ == "__main__":
    unittest.main()
```

Rodar: `python -m pytest test_requisicoes_skip_existentes.py -q` (ou
`python -m unittest test_requisicoes_skip_existentes`). Deve passar.

Commit: `requisicoes: extrai numeros existentes do details`.

---

## Task 2 — Filtro por linha em `preparar`

**File:** `movimentos/migracao_requisicoes_2026.py`

Assinatura (l. 1367):

```python
def preparar(engine, arquivo: Path = ARQUIVO_FONTE,
             engine_legado=None,
             ignorar_requisicoes: set[str] | None = None
             ) -> tuple[list[Cabecalho], list[dict]]:
```

Depois do loop que monta `linhas` (l. 1400-1406) e **antes** de
`cabecalhos = agrupar(linhas)` (l. 1411), insira:

```python
    if ignorar_requisicoes:
        puladas = {l.planilha for l in linhas
                   if l.numero in ignorar_requisicoes}
        if puladas:
            linhas = [l for l in linhas if l.numero not in ignorar_requisicoes]
            auditoria = [a for a in auditoria if a.get("linha") not in puladas]
            print(f"\n   ⏭️  Linhas de requisições já existentes puladas: "
                  f"{len(puladas):,}")
```

Motivo do filtro por linha (não por cabeçalho): ver spec — 19 cabeçalhos
misturam requisições distintas.

Sem teste novo (depende de DB); coberto pela verificação da Task 4.

Commit: `requisicoes: pula linhas de requisicao ja existente`.

---

## Task 3 — Wiring em `main()` + default do arquivo

**File:** `movimentos/migracao_requisicoes_2026.py`

1. l. 57: `ARQUIVO_FONTE = BASE_DIR / "docs" / "requisicoes2026.csv"` (plural).

2. Em `main()`, troque o bloco das l. 1975-1997 por:

```python
    ignorar: set[str] = set()
    if not (args.force or args.replace):
        with engine_new.connect() as conn:
            ignorar = numeros_requisicoes_existentes(conn)

    cabecalhos, auditoria = preparar(engine_new, args.arquivo, engine_legado,
                                     ignorar_requisicoes=ignorar)
    destino = salvar_auditoria(auditoria, args.auditoria)
    print(f"\n📄 Auditoria: {destino}")
    if ignorar:
        print(f"⏭️  Requisições já existentes no banco: {len(ignorar):,}")
    imprimir_resumo(cabecalhos, auditoria)
    salvar_relatorio_nao_migradas(auditoria)

    if not args.execute or args.dry_run:
        print("\n🔒 Dry-run: nada foi gravado. Use --execute para gravar.")
        return

    if not cabecalhos:
        print("\n✅ Nenhuma requisição nova para gravar.")
        return

    if args.replace:
        removidos = remover_execucao_anterior(engine_new)
        print("\n🧹 Execução anterior removida: " + " | ".join(
            f"{k} {v:,}" for k, v in removidos.items()))
```

Isto remove o gate "tudo-ou-nada" (l. 1990-1997). `--force`/`--replace` seguem
gravando tudo (filtro desligado). O restante de `main` (chamada `criar`,
impressão de stats) fica igual.

3. Documentação: atualize o docstring do módulo (l. 1) e o `help` de `--force`
   (l. 1960-1961) para "cria mesmo as já existentes".

Commit: `requisicoes: skip-existing diario no main + arquivo plural`.

---

## Task 4 — Verificação (DB local)

Base local: `controle-interno` em `127.0.0.1:3307` (`root`/`root`).

1. Dry-run no arquivo novo:
   `python main.py --tarefa requisicoes -- --dry-run`
   Esperado: "Requisições já existentes ... 114", resumo com
   ~495 cabeçalhos novos, `🔒 Dry-run`.

2. Idempotência (dry-run logo após um execute, ou 2ª vez):
   rodar `--execute` uma vez; rodar de novo → "Nenhuma requisição nova".

3. Suíte: `python -m pytest -q` (ou `python -m unittest discover`) — tudo verde,
   incluindo `test_requisicoes_*`.

4. Sanidade: contagem de `service_orders` com o marcador aumenta só pelas novas;
   `verificar_requisicoes_2026.py` roda sem erro.

Commit final já coberto pelas tasks.

---

## Fora de escopo / simplificações deliberadas
- Não **atualiza** requisições existentes (mesmo se `Req` mudou).
- Chave = `Coluna 2` puro (sem Ofício). 5 nºs têm >1 Ofício; refinar para
  `Coluna 2 + Ofício` só se aparecer colisão real.
- `Coluna 2` nunca vazio no arquivo atual (0/3442), então não há nº sem chave.
