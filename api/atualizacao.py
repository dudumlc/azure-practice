"""
Atualização completa do botão "Verificar agora": STJ, depois STF, depois os vetores dos julgados novos.

job.executar_job() chama atualizar_tudo() (no lugar de atualizar(), do STJ). Cada fonte é independente: se uma falhar
ou for recusada, as outras rodam mesmo assim. Tudo cabe na mesma chamada (~35 s): o tempo é repartido, com uma reserva
para o STF e outra para os vetores, e o que não couber fica para a próxima vez que o botão for apertado.

Devolve o mesmo formato de atualizar() (estado, edicoes_novas, julgados_novos, a_revisar, mensagem) mais `vetores`.
"""
import os
import time

RESERVA_STF_S = 10          # tempo que o STJ deixa para o STF (conferir a planilha + gravar)
RESERVA_VETORES_S = 8       # tempo que o STJ e o STF deixam para os vetores
MINIMO_STF_S = 5            # menos que isso não dá para conferir a planilha
VAZIO = {"estado": "sem_novidade", "edicoes_novas": [], "julgados_novos": 0, "a_revisar": {}, "particoes": [], "mensagem": ""}


def _rodar(passo, *args, **kwargs):
    """Uma fonte que quebra não derruba as outras: vira estado "erro" daquela fonte."""
    try:
        return passo(*args, **kwargs)
    except Exception as erro:
        return {**VAZIO, "estado": "erro", "mensagem": f"{type(erro).__name__}: {erro}"}


def combinar(stj, stf, vetores):
    estados = [stj["estado"], stf["estado"]]
    falhas = [e for e in estados if e in ("erro", "bloqueio")]
    novos = (stj.get("julgados_novos") or 0) + (stf.get("julgados_novos") or 0)
    if "parcial" in estados:
        estado = "parcial"                                   # acabou o tempo: o botão libera na hora para continuar
    elif novos:
        estado = "ok"
    elif falhas:
        estado = "erro" if "erro" in falhas else "bloqueio"
    else:
        estado = "sem_novidade"
    mensagem = " ".join(m for m in (stj.get("mensagem"), stf.get("mensagem"), (vetores or {}).get("mensagem")) if m)
    return {"estado": estado, "mensagem": mensagem,
            "edicoes_novas": list(stj.get("edicoes_novas") or []) + list(stf.get("edicoes_novas") or []),
            "julgados_novos": novos,
            "a_revisar": {**(stj.get("a_revisar") or {}), **(stf.get("a_revisar") or {})},
            "vetores": {k: (vetores or {}).get(k, 0) for k in ("gerados", "pendentes")}}


def atualizar_tudo(container, progresso=None, orcamento_s=None, relogio=time.monotonic,
                   rodar_stj=None, rodar_stf=None, rodar_vetores=None, chave_api=None):
    if rodar_stj is None:
        from atualizar import atualizar as rodar_stj        # importado aqui: pdfplumber só carrega quando o botão é apertado
    if rodar_stf is None:
        from atualizar_stf import atualizar_stf as rodar_stf
    if rodar_vetores is None:
        from vetores import vetorizar as rodar_vetores
    chave_api = chave_api if chave_api is not None else os.environ.get("GEMINI_API_KEY")
    progresso = progresso or (lambda texto: None)
    inicio = relogio()

    def gasto():
        return relogio() - inicio

    def com_orcamento(reserva):
        return {} if orcamento_s is None else {"orcamento_s": max(orcamento_s - gasto() - reserva, 0)}

    stj = _rodar(rodar_stj, container, progresso=progresso, **com_orcamento(RESERVA_STF_S + RESERVA_VETORES_S))

    if orcamento_s is not None and orcamento_s - gasto() - RESERVA_VETORES_S < MINIMO_STF_S:
        stf = {**VAZIO, "estado": "parcial", "mensagem": "Não deu tempo de conferir o STF nesta chamada. Aperte o botão de novo."}
    else:
        stf = _rodar(rodar_stf, container, progresso=progresso, **com_orcamento(RESERVA_VETORES_S))

    particoes = [e for e in stj.get("edicoes_novas") or []] + list(stf.get("particoes") or [])
    vetores = _rodar(rodar_vetores, container, particoes, chave_api, progresso=progresso,
                     **({} if orcamento_s is None else {"orcamento_s": orcamento_s - gasto()}))
    if "gerados" not in vetores:                              # o passo quebrou: não derruba o que já foi gravado
        vetores = {"gerados": 0, "pendentes": 0, "mensagem": f"Busca por descrição: falha ao gerar vetores ({vetores.get('mensagem', '')})."}
    return combinar(stj, stf, vetores)
