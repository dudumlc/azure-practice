"""
Ajuste único: passa o campo `secao` dos julgados do STF para MAIÚSCULAS ("Plenário" -> "PLENÁRIO"),
como o STJ já grava ("PRIMEIRA TURMA"), para os dois tribunais compartilharem o mesmo filtro de seção/órgão.

- Só toca no campo `secao` (os vetores e o resto do documento ficam como estão).
- Só altera o que ainda não está em maiúsculas; rodar de novo não faz nada.
- Cargas futuras (`importar_informativos_stf.py`) já gravam em maiúsculas.

Uso (raiz do projeto, com COSMOS_CONNECTION_STRING definida com `set`):
    python ingestao/ajustar_secao_stf.py --dry-run
    python ingestao/ajustar_secao_stf.py
"""
import argparse
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "api"))
from registro_stf import TIPO_INFORMATIVO_STF  # noqa: E402


def tentar(funcao, *args, tentativas=5, **kwargs):
    for n in range(1, tentativas + 1):
        try:
            return funcao(*args, **kwargs)
        except Exception as erro:
            if n == tentativas or "NotFound" in type(erro).__name__:
                raise
            time.sleep(2 ** n)


def ajustar(container, dry_run=False, progresso=print):
    docs = tentar(lambda: list(container.query_items(
        "SELECT c.id, c.edicao, c.secao FROM c WHERE c.tipo = @t",
        parameters=[{"name": "@t", "value": TIPO_INFORMATIVO_STF}], enable_cross_partition_query=True)))
    pendentes = [d for d in docs if d.get("secao") and d["secao"] != d["secao"].upper()]
    resumo = {"total": len(docs), "a_ajustar": len(pendentes), "ajustados": 0}
    progresso(f"Informativos do STF no acervo: {len(docs)} | a ajustar: {len(pendentes)}")
    if dry_run:
        return resumo
    for i, d in enumerate(pendentes, 1):
        tentar(container.patch_item, item=d["id"], partition_key=d["edicao"],
               patch_operations=[{"op": "replace", "path": "/secao", "value": d["secao"].upper()}])
        resumo["ajustados"] += 1
        if i % 500 == 0:
            progresso(f"  {i}/{len(pendentes)}")
    return resumo


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--dry-run", action="store_true", help="só conta quantos seriam ajustados")
    a = p.parse_args()
    from azure.cosmos import CosmosClient
    cliente = CosmosClient.from_connection_string(os.environ["COSMOS_CONNECTION_STRING"])
    container = (cliente.get_database_client(os.environ.get("COSMOS_DATABASE", "jurisprudencia"))
                 .get_container_client(os.environ.get("COSMOS_CONTAINER", "acervo")))
    resumo = ajustar(container, dry_run=a.dry_run)
    print("--dry-run: nada foi gravado." if a.dry_run else f"Ajustados: {resumo['ajustados']}. Pronto.")


if __name__ == "__main__":
    main()
