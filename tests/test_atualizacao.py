"""
Testa api/atualizacao.py: o botão "Verificar agora" completo (STJ + STF + vetores) e como os resultados se combinam.
Sem Azure e sem internet.

    python tests/test_atualizacao.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "api"))
from atualizacao import RESERVA_STF_S, RESERVA_VETORES_S, atualizar_tudo, combinar  # noqa: E402
from atualizar_stf import atualizar_stf  # noqa: E402
from falsos import SessaoFalsa, base_stf, linha, xlsx  # noqa: E402
from vetores import vetorizar  # noqa: E402


def stj(estado="sem_novidade", novas=(), julgados=0, **extra):
    return {"estado": estado, "edicoes_novas": list(novas), "julgados_novos": julgados, "a_revisar": {},
            "mensagem": {"ok": f"{len(novas)} edição(ões) nova(s): {', '.join(novas)}; {julgados} julgados.",
                         "sem_novidade": "Nenhuma edição nova no site do STJ.",
                         "bloqueio": "O site do STJ recusou o pedido (HTTP 403).", "erro": "Falha na edição 0912.",
                         "parcial": "Gravei 0912, mas o tempo acabou."}[estado], **extra}


def stf(estado="sem_novidade", novas=(), julgados=0, particoes=(), **extra):
    return {"estado": estado, "edicoes_novas": list(novas), "julgados_novos": julgados, "a_revisar": {},
            "particoes": list(particoes), "mensagem": {"ok": f"STF: {julgados} julgados.", "sem_novidade": "Nenhuma edição nova no STF.",
                                                       "bloqueio": "O site do STF recusou o pedido (HTTP 403).", "erro": "Falha no STF.",
                                                       "parcial": "A planilha do STF demorou."}[estado], **extra}


def vet(gerados=0, pendentes=0, mensagem=""):
    return {"gerados": gerados, "pendentes": pendentes, "mensagem": mensagem}


def rodar(resultado_stj=None, resultado_stf=None, resultado_vet=None, chamadas=None, **kw):
    chamadas = chamadas if chamadas is not None else []

    def f_stj(container, progresso=None, **k):
        chamadas.append(("stj", k))
        if isinstance(resultado_stj, Exception):
            raise resultado_stj
        return resultado_stj or stj()

    def f_stf(container, progresso=None, **k):
        chamadas.append(("stf", k))
        if isinstance(resultado_stf, Exception):
            raise resultado_stf
        return resultado_stf or stf()

    def f_vet(container, particoes, chave, progresso=None, **k):
        chamadas.append(("vetores", particoes, chave, k))
        if isinstance(resultado_vet, Exception):
            raise resultado_vet
        return resultado_vet or vet()
    return atualizar_tudo(None, rodar_stj=f_stj, rodar_stf=f_stf, rodar_vetores=f_vet, chave_api="chave", **kw)


def test_tudo_sem_novidade():
    r = rodar()
    assert r["estado"] == "sem_novidade" and r["julgados_novos"] == 0
    assert "STJ" in r["mensagem"] and "STF" in r["mensagem"]
    assert r["vetores"] == {"gerados": 0, "pendentes": 0}


def test_novidade_nos_dois_junta_edicoes_julgados_e_revisao():
    s1 = stj("ok", ["0912"], 12)
    s1["a_revisar"] = {"0912": ["contagem"]}
    s2 = stf("ok", ["STF 1239"], 8, ["informativo-stf-1239"])
    s2["a_revisar"] = {"STF 1239": ["1 julgado(s) sem ramo informado"]}
    chamadas = []
    r = rodar(s1, s2, vet(20, 0, "Busca por descrição: 20 julgado(s) indexado(s)."), chamadas)
    assert r["estado"] == "ok" and r["julgados_novos"] == 20 and r["edicoes_novas"] == ["0912", "STF 1239"]
    assert set(r["a_revisar"]) == {"0912", "STF 1239"} and r["vetores"] == {"gerados": 20, "pendentes": 0}
    assert "0912" in r["mensagem"] and "STF: 8 julgados." in r["mensagem"] and "20 julgado(s) indexado(s)" in r["mensagem"]
    assert [c[0] for c in chamadas] == ["stj", "stf", "vetores"]
    assert chamadas[2][1] == ["0912", "informativo-stf-1239"] and chamadas[2][2] == "chave"   # os vetores recebem as duas edições


def test_uma_fonte_falhando_nao_impede_a_outra():
    r = rodar(stj("bloqueio"), stf("ok", ["STF 1239"], 8, ["informativo-stf-1239"]))
    assert r["estado"] == "ok" and r["julgados_novos"] == 8
    assert "recusou" in r["mensagem"] and "STF: 8 julgados." in r["mensagem"]


def test_fonte_que_quebra_vira_erro_so_dela():
    r = rodar(RuntimeError("deu ruim"), stf("ok", ["STF 1239"], 8, ["informativo-stf-1239"]))
    assert r["estado"] == "ok" and "RuntimeError: deu ruim" in r["mensagem"]
    r = rodar(stj(), RuntimeError("planilha"))
    assert r["estado"] == "erro" and "RuntimeError: planilha" in r["mensagem"]


def test_so_falhas_o_estado_e_o_pior():
    assert rodar(stj("bloqueio"), stf("bloqueio"))["estado"] == "bloqueio"
    assert rodar(stj("bloqueio"), stf("erro"))["estado"] == "erro"
    assert rodar(stj("erro"), stf())["estado"] == "erro"


def test_parcial_de_qualquer_fonte_libera_o_botao_na_hora():
    assert rodar(stj("parcial", ["0912"], 12), stf())["estado"] == "parcial"
    assert rodar(stj(), stf("parcial"))["estado"] == "parcial"


def test_falha_nos_vetores_nao_derruba_o_que_foi_gravado():
    r = rodar(stj("ok", ["0912"], 12), stf(), RuntimeError("Gemini fora"))
    assert r["estado"] == "ok" and r["julgados_novos"] == 12 and r["vetores"] == {"gerados": 0, "pendentes": 0}
    assert "falha ao gerar vetores" in r["mensagem"]


def test_pendentes_de_vetor_aparecem_no_resultado():
    r = rodar(stj(), stf(), vet(0, 7, "Busca por descrição: 7 julgado(s) ainda sem vetor."))
    assert r["estado"] == "sem_novidade" and r["vetores"] == {"gerados": 0, "pendentes": 7} and "ainda sem vetor" in r["mensagem"]


def test_tempo_e_repartido_entre_as_tres_etapas():
    chamadas = []
    tempo = [0.0]

    def relogio():
        return tempo[0]

    def f_stj(container, progresso=None, orcamento_s=None):
        chamadas.append(("stj", orcamento_s))
        tempo[0] += 5
        return stj()

    def f_stf(container, progresso=None, orcamento_s=None):
        chamadas.append(("stf", orcamento_s))
        tempo[0] += 4
        return stf()

    def f_vet(container, particoes, chave, progresso=None, orcamento_s=None):
        chamadas.append(("vetores", orcamento_s))
        return vet()
    atualizar_tudo(None, orcamento_s=35, relogio=relogio, rodar_stj=f_stj, rodar_stf=f_stf, rodar_vetores=f_vet, chave_api="c")
    assert chamadas == [("stj", 35 - RESERVA_STF_S - RESERVA_VETORES_S), ("stf", 35 - 5 - RESERVA_VETORES_S), ("vetores", 35 - 9)]


def test_stj_demorado_pula_o_stf_e_avisa():
    chamadas = []
    tempo = [0.0]

    def f_stj(container, progresso=None, orcamento_s=None):
        tempo[0] += 30
        return stj("parcial", ["0912"], 12)
    r = atualizar_tudo(None, orcamento_s=35, relogio=lambda: tempo[0], rodar_stj=f_stj,
                       rodar_stf=lambda *a, **k: chamadas.append("stf") or stf(),
                       rodar_vetores=lambda *a, **k: chamadas.append("vet") or vet(), chave_api="c")
    assert "stf" not in chamadas and "vet" in chamadas                          # os vetores do que o STJ gravou ainda rodam
    assert r["estado"] == "parcial" and "Não deu tempo de conferir o STF" in r["mensagem"]


def test_sem_orcamento_nao_repassa_limite():
    chamadas = []
    rodar(chamadas=chamadas)
    assert chamadas[0] == ("stj", {}) and chamadas[1] == ("stf", {})


def test_de_ponta_a_ponta_com_cosmos_e_planilha_de_mentira():
    """STF de verdade (planilha, gravação) + vetores de verdade (com Gemini de mentira); STJ sem novidade."""
    from vetores import ler_pendentes
    conteudo = xlsx([linha(Informativo="1238", **{"Número Processo": "2"}),
                     linha(Informativo="1239", **{"Número Processo": "3"}),
                     linha(Informativo="1239", **{"Número Processo": "4", "Título": "Outro tema"})])
    c = base_stf(ultima=1238)
    from atualizar_stf import ler_linhas
    from registro_stf import montar_docs
    for d in montar_docs([l for l in ler_linhas(conteudo) if l["Informativo"] == "1238"])[0]:
        c.upsert_item({**d, "embedding": [0.0, 1.0]})                          # a 1238 já estava na base, com vetor
    sessao = SessaoFalsa(conteudo)

    def gemini(textos, tipo, chave, **kw):
        return [[1.0, 0.0] for _ in textos]
    r = atualizar_tudo(c, orcamento_s=35, rodar_stj=lambda container, progresso=None, **k: stj(),
                       rodar_stf=lambda container, progresso=None, **k: atualizar_stf(container, sessao=sessao, progresso=progresso, **k),
                       rodar_vetores=lambda container, particoes, chave, progresso=None, **k: vetorizar(container, particoes, chave, progresso=progresso, embutir_fn=gemini, **k),
                       chave_api="chave")
    assert r["estado"] == "ok" and r["julgados_novos"] == 2 and r["edicoes_novas"] == ["STF 1239"]
    assert r["vetores"] == {"gerados": 2, "pendentes": 0}
    novos = [d for (e, _), d in c.docs.items() if e == "informativo-stf-1239"]
    assert len(novos) == 2 and all(d["embedding"] == [1.0, 0.0] for d in novos)
    assert ler_pendentes(c) == []


if __name__ == "__main__":
    ok = 0
    for nome, f in sorted(globals().items()):
        if nome.startswith("test_"):
            f(); ok += 1; print("ok ", nome)
    print(f"\n{ok} testes passaram")
