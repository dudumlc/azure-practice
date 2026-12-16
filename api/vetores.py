"""
Vetores (embeddings) dos julgados novos, dentro do botão "Verificar agora".

Depois que o STJ e o STF gravam edições novas, este passo vetoriza os julgados dessas edições (um lote só do Gemini) e
grava só o campo do vetor com `patch`, sem regravar o documento. Se o Gemini recusar (limite de uso) ou não houver tempo,
as edições ficam anotadas no documento "pendentes-vetor" (partição "_meta") e a próxima verificação tenta de novo.

Só cuida do dia a dia (dezenas de julgados por semana). O atraso grande (todo o STF) continua no ingestao/gerar_embeddings.py.
"""
import time

from cosmos_util import agora, tentar
from embeddings import DIMENSOES, LOTE, MODELO, CotaEsgotada, ErroGemini, embutir, texto_do_julgado
from registro_julgado import META_PARTICAO

PENDENTES_ID = "pendentes-vetor"
MAX_POR_CHAMADA = LOTE                # um lote só: cabe em poucos segundos
TEMPO_MINIMO_S = 6                    # sem isso a chamada ao Gemini não compensa: fica para a próxima verificação
TIMEOUT_MAXIMO_S = 20


def ler_pendentes(container):
    try:
        return list(tentar(container.read_item, PENDENTES_ID, partition_key=META_PARTICAO).get("edicoes") or [])
    except Exception as erro:
        if "NotFound" in type(erro).__name__:
            return []
        raise


def gravar_pendentes(container, edicoes):
    tentar(container.upsert_item, {"id": PENDENTES_ID, "edicao": META_PARTICAO, "edicoes": sorted(set(edicoes)),
                                   "atualizado_em": agora()})


def sem_vetor_na_edicao(container, edicao):
    return list(tentar(lambda: list(container.query_items(
        "SELECT c.id, c.edicao, c.tema, c.destaque FROM c WHERE c.edicao = @e AND NOT IS_DEFINED(c.embedding)",
        parameters=[{"name": "@e", "value": edicao}], partition_key=edicao))))


def vetorizar(container, edicoes_novas, chave_api, progresso=None, orcamento_s=None, relogio=time.monotonic,
              sessao=None, embutir_fn=embutir):
    """-> {"gerados": n, "pendentes": n, "mensagem": str}. `edicoes_novas` são nomes de partição (STJ '0912', STF 'informativo-stf-1239')."""
    progresso = progresso or (lambda texto: None)
    inicio = relogio()
    resultado = {"gerados": 0, "pendentes": 0, "mensagem": ""}

    ordem = []
    for e in list(ler_pendentes(container)) + list(edicoes_novas):
        if e not in ordem:
            ordem.append(e)
    if not ordem:
        return resultado

    faltam = []
    for e in ordem:
        faltam += [d for d in sem_vetor_na_edicao(container, e) if texto_do_julgado(d)]     # sem texto não há o que vetorizar
    if not faltam:
        if ler_pendentes(container):
            gravar_pendentes(container, [])
        return resultado

    def adiar(motivo, itens):
        gravar_pendentes(container, {d["edicao"] for d in itens})
        resultado["pendentes"] = len(itens)
        resultado["mensagem"] = f"Busca por descrição: {len(itens)} julgado(s) ainda sem vetor ({motivo}); a próxima verificação tenta de novo."

    restante = None if orcamento_s is None else orcamento_s - (relogio() - inicio)
    if not chave_api:
        adiar("falta a chave do Gemini no servidor", faltam)
        return resultado
    if restante is not None and restante < TEMPO_MINIMO_S:
        adiar("faltou tempo nesta chamada", faltam)
        return resultado

    lote = faltam[:MAX_POR_CHAMADA]
    progresso(f"Vetorizando {len(lote)} julgado(s)…")
    try:
        import requests
        vetores = embutir_fn([texto_do_julgado(d) for d in lote], "RETRIEVAL_DOCUMENT", chave_api,
                             sessao=sessao or requests, progresso=lambda t: None, lote=len(lote), pausa=0, tentativas=1,
                             timeout=TIMEOUT_MAXIMO_S if restante is None else max(5, min(TIMEOUT_MAXIMO_S, restante - 2)))
    except CotaEsgotada:
        adiar("limite de uso do Gemini", faltam)
        return resultado
    except Exception as erro:                                    # ErroGemini, rede fora do ar...
        adiar(f"Gemini: {type(erro).__name__}", faltam)
        return resultado

    ficaram = list(faltam[len(lote):])
    for d, v in zip(lote, vetores):
        try:
            tentar(container.patch_item, item=d["id"], partition_key=d["edicao"], patch_operations=[
                {"op": "add", "path": "/embedding", "value": [round(x, 6) for x in v]},
                {"op": "add", "path": "/embedding_modelo", "value": MODELO},
                {"op": "add", "path": "/embedding_dim", "value": DIMENSOES}])
            resultado["gerados"] += 1
        except Exception:
            ficaram.append(d)
    if ficaram:
        adiar("o resto fica para a próxima", ficaram)
        resultado["mensagem"] = (f"Busca por descrição: {resultado['gerados']} julgado(s) indexado(s), "
                                 f"{len(ficaram)} ainda sem vetor (a próxima verificação continua).")
    else:
        if ler_pendentes(container):
            gravar_pendentes(container, [])
        resultado["mensagem"] = f"Busca por descrição: {resultado['gerados']} julgado(s) indexado(s)."
    return resultado
