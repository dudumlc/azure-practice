"""Pequenas funções compartilhadas pelas atualizações (STF e vetores) que falam com o Cosmos DB."""
import time
from datetime import datetime, timezone


def agora():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def tentar(funcao, *args, tentativas=3, **kwargs):
    """Repete a chamada ao Cosmos quando a conexão cai, esperando mais a cada vez (documento inexistente não repete)."""
    for n in range(1, tentativas + 1):
        try:
            return funcao(*args, **kwargs)
        except Exception as erro:
            if n == tentativas or "NotFound" in type(erro).__name__:
                raise
            time.sleep(2 ** n)
