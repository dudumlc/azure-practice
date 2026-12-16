"""
Testa api/vetores.py: vetores dos julgados novos dentro do botão "Verificar agora". Sem Azure, sem Gemini, sem internet.

    python tests/test_vetores.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "api"))
from embeddings import CotaEsgotada, DIMENSOES, ErroGemini  # noqa: E402
from falsos import ContainerFalso  # noqa: E402
from vetores import PENDENTES_ID, ler_pendentes, vetorizar  # noqa: E402


def doc(id, edicao, tema="Tema", destaque="Tese", **extra):
    return {"id": id, "edicao": edicao, "tema": tema, "destaque": destaque, "inteiro_teor": "texto longo", **extra}


def base(*docs):
    c = ContainerFalso()
    for d in docs:
        c.upsert_item(d)
    return c


class Gemini:
    """embutir_fn de mentira: um vetor por texto, e guarda o que recebeu."""
    def __init__(self, erro=None):
        self.erro, self.textos = erro, []

    def __call__(self, textos, tipo, chave, **kw):
        assert tipo == "RETRIEVAL_DOCUMENT" and chave == "chave"
        if self.erro:
            raise self.erro
        self.textos += textos
        return [[0.6, 0.8] for _ in textos]


def test_vetoriza_os_julgados_novos_com_patch_sem_tocar_no_resto():
    c = base(doc("a", "0912"), doc("b", "0912"), doc("z", "0911", embedding=[1.0]))
    g = Gemini()
    r = vetorizar(c, ["0912"], "chave", embutir_fn=g)
    assert r["gerados"] == 2 and r["pendentes"] == 0 and "2 julgado(s) indexado(s)" in r["mensagem"]
    assert g.textos == ["Tema\nTese", "Tema\nTese"]
    d = c.doc("0912", "a")
    assert d["embedding"] == [0.6, 0.8] and d["embedding_dim"] == DIMENSOES and d["embedding_modelo"]
    assert d["inteiro_teor"] == "texto longo" and d["tema"] == "Tema"           # o resto do documento continua igual
    assert c.doc("0911", "z")["embedding"] == [1.0]                              # quem já tinha vetor não é refeito
    assert sorted(c.patches) == [("0912", "a"), ("0912", "b")] and ler_pendentes(c) == []


def test_sem_nada_novo_nao_chama_o_gemini():
    g = Gemini()
    r = vetorizar(base(doc("a", "0912", embedding=[1.0])), ["0912"], "chave", embutir_fn=g)
    assert r == {"gerados": 0, "pendentes": 0, "mensagem": ""} and not g.textos
    assert vetorizar(base(), [], "chave", embutir_fn=g)["mensagem"] == ""


def test_cota_do_gemini_deixa_pendente_e_a_proxima_vez_resolve():
    c = base(doc("a", "0912"), doc("b", "informativo-stf-1239"))
    r = vetorizar(c, ["0912", "informativo-stf-1239"], "chave", embutir_fn=Gemini(CotaEsgotada("dia")))
    assert r["gerados"] == 0 and r["pendentes"] == 2 and "limite de uso do Gemini" in r["mensagem"]
    assert ler_pendentes(c) == ["0912", "informativo-stf-1239"] and "embedding" not in c.doc("0912", "a")
    r2 = vetorizar(c, [], "chave", embutir_fn=Gemini())                          # nova verificação, sem edição nova
    assert r2["gerados"] == 2 and r2["pendentes"] == 0 and ler_pendentes(c) == []


def test_erro_qualquer_do_gemini_nao_derruba_nada():
    c = base(doc("a", "0912"))
    r = vetorizar(c, ["0912"], "chave", embutir_fn=Gemini(ErroGemini("chave inválida")))
    assert r["pendentes"] == 1 and "ErroGemini" in r["mensagem"] and ler_pendentes(c) == ["0912"]
    r = vetorizar(c, [], "chave", embutir_fn=Gemini(ConnectionError("sem rede")))
    assert r["pendentes"] == 1 and "ConnectionError" in r["mensagem"]


def test_sem_chave_fica_pendente():
    c = base(doc("a", "0912"))
    r = vetorizar(c, ["0912"], None, embutir_fn=Gemini())
    assert r["pendentes"] == 1 and "chave do Gemini" in r["mensagem"] and ler_pendentes(c) == ["0912"]


def test_sem_tempo_fica_pendente():
    c = base(doc("a", "0912"))
    g = Gemini()
    r = vetorizar(c, ["0912"], "chave", orcamento_s=3, embutir_fn=g)
    assert r["pendentes"] == 1 and "faltou tempo" in r["mensagem"] and not g.textos


def test_so_um_lote_por_chamada_o_resto_fica_pendente():
    c = base(*[doc(f"d{i:03d}", "0912") for i in range(60)])
    r = vetorizar(c, ["0912"], "chave", embutir_fn=Gemini())
    assert r["gerados"] == 50 and r["pendentes"] == 10 and ler_pendentes(c) == ["0912"]
    r2 = vetorizar(c, [], "chave", embutir_fn=Gemini())
    assert r2["gerados"] == 10 and r2["pendentes"] == 0 and ler_pendentes(c) == []


def test_julgado_sem_texto_nao_trava_a_fila():
    c = base(doc("a", "0912", tema="", destaque=""))
    r = vetorizar(c, ["0912"], "chave", embutir_fn=Gemini())
    assert r["gerados"] == 0 and r["pendentes"] == 0 and ler_pendentes(c) == []


def test_falha_ao_gravar_um_vetor_deixa_so_ele_pendente():
    c = base(doc("a", "0912"), doc("b", "0912"))
    original = c.patch_item

    def patch(item, partition_key, patch_operations):
        if item == "b":
            raise RuntimeError("Cosmos caiu")
        return original(item, partition_key, patch_operations)
    c.patch_item = patch
    import cosmos_util
    cosmos_util.time.sleep = lambda s: None                                     # sem esperar entre as tentativas do teste
    r = vetorizar(c, ["0912"], "chave", embutir_fn=Gemini())
    assert r["gerados"] == 1 and r["pendentes"] == 1 and ler_pendentes(c) == ["0912"]


if __name__ == "__main__":
    ok = 0
    for nome, f in sorted(globals().items()):
        if nome.startswith("test_"):
            f(); ok += 1; print("ok ", nome)
    print(f"\n{ok} testes passaram")
