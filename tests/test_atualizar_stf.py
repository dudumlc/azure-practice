"""
Testa api/atualizar_stf.py: a parte do STF do botão "Verificar agora". Sem Azure e sem internet.

    python tests/test_atualizar_stf.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "api"))
from atualizar_stf import assinatura_da_planilha, atualizar_stf, ler_linhas  # noqa: E402
from falsos import SessaoFalsa, base_stf, linha, xlsx  # noqa: E402
from registro_stf import montar_docs  # noqa: E402


def planilha_com_edicoes():
    """1237 e 1238 (já na base) + 1239 (nova, 2 julgados) + 1240 (nova, sem ramo)."""
    return xlsx([linha(Informativo="1237", **{"Número Processo": "1"}),
                 linha(Informativo="1238", **{"Número Processo": "2"}),
                 linha(Informativo="1239", **{"Número Processo": "3"}),
                 linha(Informativo="1239", **{"Número Processo": "4", "Título": "Outro tema"}),
                 linha(Informativo="1240", **{"Número Processo": "5", "Ramo Direito": None})])


def com_ja_na_base(c, conteudo):
    """Põe na base os julgados das edições 1237 e 1238 da planilha, como se o importador já os tivesse criado."""
    docs, _ = montar_docs([l for l in ler_linhas(conteudo) if int(l["Informativo"]) <= 1238])
    for d in docs:
        c.upsert_item(d)
    return docs


def test_assinatura_junta_os_cabecalhos_que_existem():
    assert assinatura_da_planilha({"ETag": '"a"', "Content-Length": "10"}) == '"a"|10'
    assert assinatura_da_planilha({"last-modified": "ontem"}) == "ontem"
    assert assinatura_da_planilha({}) is None


def test_ler_linhas_de_planilha_de_verdade():
    linhas = ler_linhas(xlsx([linha(), linha(Informativo="1239")]))
    assert [l["Informativo"] for l in linhas] == ["1238", "1239"] and linhas[0]["Título"] == "Sigilo de dados cadastrais"


def test_cria_so_o_que_falta_e_atualiza_o_meta():
    conteudo = planilha_com_edicoes()
    c = base_stf(ultima=1238)
    com_ja_na_base(c, conteudo)
    antes = {k: dict(v) for k, v in c.docs.items() if k[0] != "_meta"}
    r = atualizar_stf(c, sessao=SessaoFalsa(conteudo))
    assert r["estado"] == "ok" and r["julgados_novos"] == 3
    assert r["edicoes_novas"] == ["STF 1239", "STF 1240"]
    assert r["particoes"] == ["informativo-stf-1239", "informativo-stf-1240"]
    assert len(c.criados) == 3
    for k, v in antes.items():                                   # nada do que já existia foi tocado
        assert c.docs[k] == v
    m = c.doc("_meta", "meta-stf")
    assert m["ultima_edicao"] == 1240 and m["total_edicoes"] == 12 and m["total_julgados"] == 103
    assert m["planilha_assinatura"] and m["atualizado_em"]
    assert "STF 1240" in r["a_revisar"] and "sem ramo" in r["a_revisar"]["STF 1240"][0]
    assert "1239, 1240" in r["mensagem"] and "3 julgados" in r["mensagem"]


def test_planilha_sem_mudanca_nao_baixa_de_novo():
    conteudo = planilha_com_edicoes()
    c = base_stf(ultima=1238)
    com_ja_na_base(c, conteudo)
    s = SessaoFalsa(conteudo)
    atualizar_stf(c, sessao=s)
    s.chamadas.clear()
    r = atualizar_stf(c, sessao=s)
    assert r["estado"] == "sem_novidade" and s.chamadas == ["HEAD"] and "Nenhuma edição nova" in r["mensagem"]
    assert len(c.criados) == 3                                   # nada foi criado de novo


def test_planilha_nova_sem_edicao_nova_so_guarda_a_assinatura():
    conteudo = xlsx([linha(Informativo="1238")])
    c = base_stf(ultima=1238)
    com_ja_na_base(c, conteudo)
    r = atualizar_stf(c, sessao=SessaoFalsa(conteudo, etag='"v2"'))
    assert r["estado"] == "sem_novidade" and not c.criados
    assert c.doc("_meta", "meta-stf")["planilha_assinatura"].startswith('"v2"')


def test_rodar_de_novo_com_a_planilha_mudada_nao_duplica():
    conteudo = planilha_com_edicoes()
    c = base_stf(ultima=1238)
    com_ja_na_base(c, conteudo)
    atualizar_stf(c, sessao=SessaoFalsa(conteudo, etag='"v1"'))
    r = atualizar_stf(c, sessao=SessaoFalsa(conteudo, etag='"v2"'))        # o STF mexeu no arquivo, mas não há nada novo
    assert r["estado"] == "sem_novidade" and len(c.criados) == 3


def test_julgado_novo_numa_edicao_que_ja_existia():
    c = base_stf(ultima=1238)
    antigo, _ = montar_docs([linha(Informativo="1238", **{"Número Processo": "2"})])
    c.upsert_item(antigo[0])
    conteudo = xlsx([linha(Informativo="1238", **{"Número Processo": "2"}), linha(Informativo="1238", **{"Número Processo": "9"})])
    r = atualizar_stf(c, sessao=SessaoFalsa(conteudo))
    assert r["estado"] == "ok" and r["julgados_novos"] == 1 and r["edicoes_novas"] == []
    assert "em edição que já estava na base" in r["mensagem"]
    assert c.doc("_meta", "meta-stf")["total_edicoes"] == 10 and c.doc("_meta", "meta-stf")["total_julgados"] == 101


def test_sem_meta_pede_a_carga_inicial():
    from falsos import ContainerFalso
    r = atualizar_stf(ContainerFalso(), sessao=SessaoFalsa())
    assert r["estado"] == "erro" and "importar_informativos_stf.py" in r["mensagem"]


def test_site_recusou_vira_bloqueio_e_nada_e_gravado():
    c = base_stf()
    r = atualizar_stf(c, sessao=SessaoFalsa(status_head=403))
    assert r["estado"] == "bloqueio" and "HTTP 403" in r["mensagem"] and not c.criados
    r = atualizar_stf(c, sessao=SessaoFalsa(status_head=405, status_get=429))
    assert r["estado"] == "bloqueio" and "HTTP 429" in r["mensagem"]


def test_head_nao_suportado_cai_no_download():
    conteudo = planilha_com_edicoes()
    c = base_stf(ultima=1238)
    com_ja_na_base(c, conteudo)
    r = atualizar_stf(c, sessao=SessaoFalsa(conteudo, status_head=405))
    assert r["estado"] == "ok" and r["julgados_novos"] == 3


def test_planilha_invalida_vira_erro():
    r = atualizar_stf(base_stf(), sessao=SessaoFalsa(b"isto nao e uma planilha"))
    assert r["estado"] == "erro" and "Falha ao atualizar o STF" in r["mensagem"]


def test_download_lento_vira_parcial_sem_gravar_a_assinatura():
    conteudo = planilha_com_edicoes()
    c = base_stf(ultima=1238)
    tempo = [0.0]

    def relogio():
        tempo[0] += 10                                           # cada consulta ao relógio "gasta" 10 s
        return tempo[0]
    r = atualizar_stf(c, sessao=SessaoFalsa(conteudo), orcamento_s=15, relogio=relogio)
    assert r["estado"] == "parcial" and "Aperte o botão de novo" in r["mensagem"]
    assert "planilha_assinatura" not in c.doc("_meta", "meta-stf") and not c.criados


def test_tempo_acabando_no_meio_das_edicoes_grava_o_que_deu():
    conteudo = planilha_com_edicoes()
    c = base_stf(ultima=1238)
    com_ja_na_base(c, conteudo)
    chamadas = [0]

    def relogio():
        chamadas[0] += 1
        return 0.0 if chamadas[0] <= 4 else 100.0                # acaba depois de gravar a primeira edição nova
    r = atualizar_stf(c, sessao=SessaoFalsa(conteudo), orcamento_s=50, relogio=relogio)
    assert r["estado"] == "parcial" and r["edicoes_novas"] == ["STF 1239"]
    m = c.doc("_meta", "meta-stf")
    assert m["ultima_edicao"] == 1239 and "planilha_assinatura" not in m       # a próxima verificação continua da 1240
    r2 = atualizar_stf(c, sessao=SessaoFalsa(conteudo))
    assert r2["estado"] == "ok" and r2["edicoes_novas"] == ["STF 1240"] and c.doc("_meta", "meta-stf")["ultima_edicao"] == 1240


if __name__ == "__main__":
    ok = 0
    for nome, f in sorted(globals().items()):
        if nome.startswith("test_"):
            f(); ok += 1; print("ok ", nome)
    print(f"\n{ok} testes passaram")
