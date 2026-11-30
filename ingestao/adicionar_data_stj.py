"""
Ajuste único: grava o campo `data_julgamento` ("AAAA-MM-DD") nos julgados do STJ, lendo a data do texto do
campo `processo` ("... julgado em 11/2/2025 ..."). O STF já grava esse campo; com os dois, dá para ordenar por data.

- Julgado sem data no texto (ex.: "processo não informado no informativo") recebe `data_julgamento: null`:
  o campo precisa existir, senão o Cosmos deixa o documento de fora das consultas ordenadas por data.
- Só toca em quem ainda não tem o campo (rodar de novo não faz nada) e só acrescenta esse campo.

Uso (raiz do projeto, com COSMOS_CONNECTION_STRING definida com `set`):
    python ingestao/adicionar_data_stj.py --dry-run
    python ingestao/adicionar_data_stj.py
"""
import argparse
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "api"))
from registro_julgado import data_do_processo  # noqa: E402

CONSULTA = ('SELECT c.id, c.edicao, c.processo FROM c WHERE c.edicao != "_meta" '
            'AND (NOT IS_DEFINED(c.tipo) OR c.tipo != "informativo-stf") AND NOT IS_DEFINED(c.data_julgamento)')


def tentar(funcao, *args, tentativas=5, **kwargs):
    for n in range(1, tentativas + 1):
        try:
            return funcao(*args, **kwargs)
        except Exception as erro:
            if n == tentativas or "NotFound" in type(erro).__name__:
                raise
            time.sleep(2 ** n)


def adicionar(container, dry_run=False, progresso=print):
    docs = tentar(lambda: list(container.query_items(CONSULTA, enable_cross_partition_query=True)))
    datas = [(d, data_do_processo(d.get("processo") or "")) for d in docs]
    resumo = {"sem_campo": len(docs), "com_data": sum(1 for _, v in datas if v), "sem_data": sum(1 for _, v in datas if not v),
              "gravados": 0}
    progresso(f"Julgados do STJ sem o campo: {resumo['sem_campo']} | com data no texto: {resumo['com_data']} | sem data: {resumo['sem_data']}")
    if dry_run:
        return resumo
    for i, (d, valor) in enumerate(datas, 1):
        tentar(container.patch_item, item=d["id"], partition_key=d["edicao"],
               patch_operations=[{"op": "add", "path": "/data_julgamento", "value": valor}])
        resumo["gravados"] += 1
        if i % 500 == 0:
            progresso(f"  {i}/{len(datas)}")
    return resumo


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--dry-run", action="store_true", help="só conta, sem gravar")
    a = p.parse_args()
    from azure.cosmos import CosmosClient
    cliente = CosmosClient.from_connection_string(os.environ["COSMOS_CONNECTION_STRING"])
    container = (cliente.get_database_client(os.environ.get("COSMOS_DATABASE", "jurisprudencia"))
                 .get_container_client(os.environ.get("COSMOS_CONTAINER", "acervo")))
    resumo = adicionar(container, dry_run=a.dry_run)
    print("--dry-run: nada foi gravado." if a.dry_run else f"Gravados: {resumo['gravados']}. Pronto.")


if __name__ == "__main__":
    main()
