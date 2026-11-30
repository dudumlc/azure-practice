"""
Exporta o acervo para um arquivo .zip pequeno, para conferir os dados (por exemplo, enviar a quem for revisar).

- Leva os campos do julgado, mas NÃO os vetores (embedding) nem o texto completo: do inteiro teor vão só o
  tamanho e os primeiros 300 caracteres. Cada julgado também diz se já tem vetor (`tem_vetor`).
- Só lê o banco: não altera nada. Custa poucos RU (uns minutos de leitura no plano gratuito).
- Saída: outputs/acervo_export.zip (um arquivo .jsonl dentro, um julgado por linha).

Uso (raiz do projeto, com COSMOS_CONNECTION_STRING definida com `set`):
    python ingestao/exportar_acervo.py
    python ingestao/exportar_acervo.py --saida outputs/outro_nome.zip
"""
import argparse
import json
import os
import time
import zipfile

CAMPOS = ("c.id, c.edicao, c.tipo, c.processo_principal, c.processo, c.secao, c.ramos, c.tema, c.destaque, "
          "c.destaque_fonte, c.link, c.obs, c.resumo_ia, c.relator, c.redator, c.data_julgamento, c.materia, "
          "c.legislacao, c.repercussao_geral, c.tema_rg, c.embedding_modelo, "
          "IS_DEFINED(c.embedding) AS tem_vetor, LENGTH(c.inteiro_teor) AS tamanho_teor, "
          "LEFT(c.inteiro_teor, 300) AS inicio_teor")
CONSULTA = f'SELECT {CAMPOS} FROM c WHERE c.edicao != "_meta"'
CONSULTA_META = 'SELECT * FROM c WHERE c.edicao = "_meta" AND c.id != "cota_busca"'


def tentar(funcao, *args, tentativas=5, **kwargs):
    for n in range(1, tentativas + 1):
        try:
            return funcao(*args, **kwargs)
        except Exception as erro:
            if n == tentativas or "NotFound" in type(erro).__name__:
                raise
            time.sleep(2 ** n)


def limpar(doc):
    """Tira os campos internos do Cosmos (_rid, _etag...)."""
    return {k: v for k, v in doc.items() if not k.startswith("_")}


def exportar(container, saida, progresso=print):
    """-> número de julgados gravados (os documentos de controle vão junto, em linhas à parte)."""
    docs = tentar(lambda: list(container.query_items(CONSULTA, enable_cross_partition_query=True)))
    metas = tentar(lambda: list(container.query_items(CONSULTA_META, enable_cross_partition_query=True)))
    os.makedirs(os.path.dirname(saida) or ".", exist_ok=True)
    with zipfile.ZipFile(saida, "w", zipfile.ZIP_DEFLATED) as z:
        linhas = [json.dumps(limpar(d), ensure_ascii=False) for d in metas + docs]
        z.writestr("acervo_export.jsonl", "\n".join(linhas) + "\n")
    progresso(f"{len(docs)} julgados + {len(metas)} documentos de controle -> {saida} ({os.path.getsize(saida) / 1e6:.1f} MB)")
    return len(docs)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--saida", default=os.path.join("outputs", "acervo_export.zip"))
    a = p.parse_args()
    from azure.cosmos import CosmosClient
    cliente = CosmosClient.from_connection_string(os.environ["COSMOS_CONNECTION_STRING"])
    container = (cliente.get_database_client(os.environ.get("COSMOS_DATABASE", "jurisprudencia"))
                 .get_container_client(os.environ.get("COSMOS_CONTAINER", "acervo")))
    exportar(container, a.saida)


if __name__ == "__main__":
    main()
