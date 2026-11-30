"""
Importa a planilha oficial dos Informativos do STF para o container `acervo`.

- Só CRIA documentos novos (o id é estável): rodar de novo não duplica nem apaga os vetores já gerados.
- Planilha: http://www.stf.jus.br/arquivo/cms/informativoSTF/anexo/Informativo_Dados/Dados_InformativosSTF.xlsx
  (use --baixar para baixá-la, ou passe --arquivo com a que você já tem).
- Os vetores (busca por descrição) são gerados depois por `gerar_embeddings.py`, que já pega os documentos sem vetor.
- Grava também o documento `meta-stf` (última edição do STF), separado do `meta` do STJ.

Uso (raiz do projeto, com COSMOS_CONNECTION_STRING definida com `set`):
    python ingestao/importar_informativos_stf.py --arquivo outputs/Dados_InformativosSTF.xlsx --dry-run
    python ingestao/importar_informativos_stf.py --arquivo outputs/Dados_InformativosSTF.xlsx
    python ingestao/importar_informativos_stf.py --baixar            # baixa a planilha atual e importa
    python ingestao/importar_informativos_stf.py --arquivo ... --desde 1000    # só edições >= 1000
"""
import argparse
import os
import sys
import time
from collections import Counter

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "api"))
from registro_stf import (META_ID_STF, TIPO_INFORMATIVO_STF, montar_docs, montar_meta_stf,  # noqa: E402
                          numero_da_edicao)

URL_PLANILHA = "http://www.stf.jus.br/arquivo/cms/informativoSTF/anexo/Informativo_Dados/Dados_InformativosSTF.xlsx"
CAMINHO_PADRAO = os.path.join("outputs", "Dados_InformativosSTF.xlsx")
USER_AGENT = "buscador-jurisprudencia/0.1 (uso pessoal)"


def baixar_planilha(destino, sessao=None):
    import requests
    sessao = sessao or requests
    resposta = sessao.get(URL_PLANILHA, headers={"User-Agent": USER_AGENT}, timeout=120)
    if resposta.status_code != 200:
        raise SystemExit(f"O STF respondeu HTTP {resposta.status_code} ao baixar a planilha. "
                         f"Baixe pelo navegador ({URL_PLANILHA}) e use --arquivo.")
    os.makedirs(os.path.dirname(destino) or ".", exist_ok=True)
    with open(destino, "wb") as f:
        f.write(resposta.content)
    return destino


def ler_planilha(caminho):
    """Primeira aba da planilha -> lista de dicionários (cabeçalho da linha 1 como chave)."""
    from openpyxl import load_workbook
    wb = load_workbook(caminho, read_only=True, data_only=True)
    try:
        linhas = wb.worksheets[0].iter_rows(values_only=True)
        cabecalho = [str(c).strip() if c is not None else "" for c in next(linhas)]
        return [dict(zip(cabecalho, valores)) for valores in linhas if any(v is not None for v in valores)]
    finally:
        wb.close()      # no Windows o arquivo ficaria preso (não dá para apagar nem sobrescrever)


def so_desde(docs, desde):
    return [d for d in docs if numero_da_edicao(d["edicao"]) >= desde]


def tentar(funcao, *args, tentativas=5, **kwargs):
    for n in range(1, tentativas + 1):
        try:
            return funcao(*args, **kwargs)
        except Exception as erro:
            if n == tentativas or "NotFound" in type(erro).__name__:
                raise
            time.sleep(2 ** n)


def ids_existentes(container):
    return {r for r in tentar(lambda: list(container.query_items(
        "SELECT VALUE c.id FROM c WHERE c.tipo = @t",
        parameters=[{"name": "@t", "value": TIPO_INFORMATIVO_STF}], enable_cross_partition_query=True)))}


def relatorio(docs, ignoradas):
    por_fonte = Counter(d["destaque_fonte"] for d in docs)
    edicoes = sorted({numero_da_edicao(d["edicao"]) for d in docs})
    print(f"Julgados: {len(docs)} | edições: {len(edicoes)} ({edicoes[0]} a {edicoes[-1]}) | linhas ignoradas: {ignoradas}")
    print("Destaque vindo de:", dict(por_fonte))
    print("Sem ramo:", sum(1 for d in docs if not d["ramos"]), "| sem data:", sum(1 for d in docs if not d["data_julgamento"]))


def importar(container, docs, dry_run=False, progresso=print):
    existentes = ids_existentes(container)
    novos = [d for d in docs if d["id"] not in existentes]
    progresso(f"Já no acervo: {len(docs) - len(novos)} | a criar: {len(novos)}")
    resumo = {"ja_existiam": len(docs) - len(novos), "criados": 0}
    if dry_run:
        return resumo
    from azure.cosmos.exceptions import CosmosResourceExistsError
    for i, doc in enumerate(novos, 1):
        try:
            tentar(container.create_item, doc)
        except CosmosResourceExistsError:
            continue
        resumo["criados"] += 1
        if i % 200 == 0:
            progresso(f"  {i}/{len(novos)}")
    tentar(container.upsert_item, montar_meta_stf(docs))
    return resumo


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--arquivo", default=CAMINHO_PADRAO)
    p.add_argument("--baixar", action="store_true", help="baixa a planilha do STF para --arquivo antes de importar")
    p.add_argument("--desde", type=int, default=1, help="só edições a partir deste número")
    p.add_argument("--dry-run", action="store_true", help="lê a planilha e conta o que seria criado, sem gravar")
    a = p.parse_args()

    if a.baixar:
        print("Baixando a planilha do STF…")
        baixar_planilha(a.arquivo)
    docs, ignoradas = montar_docs(ler_planilha(a.arquivo))
    docs = so_desde(docs, a.desde)
    relatorio(docs, ignoradas)

    from azure.cosmos import CosmosClient
    cliente = CosmosClient.from_connection_string(os.environ["COSMOS_CONNECTION_STRING"])
    container = (cliente.get_database_client(os.environ.get("COSMOS_DATABASE", "jurisprudencia"))
                 .get_container_client(os.environ.get("COSMOS_CONTAINER", "acervo")))
    resumo = importar(container, docs, dry_run=a.dry_run)
    if a.dry_run:
        print("--dry-run: nada foi gravado.")
        return
    total = list(container.query_items("SELECT VALUE COUNT(1) FROM c WHERE c.tipo = @t",
                                       parameters=[{"name": "@t", "value": TIPO_INFORMATIVO_STF}],
                                       enable_cross_partition_query=True))[0]
    print(f"Criados: {resumo['criados']} | informativos do STF no acervo agora: {total} (meta: {META_ID_STF}).")
    print("Próximo passo: python ingestao/gerar_embeddings.py --limite 900   (um lote por dia no plano gratuito)")


if __name__ == "__main__":
    main()