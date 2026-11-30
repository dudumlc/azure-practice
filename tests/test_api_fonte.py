"""
Testa o parâmetro `fonte` (stj | stf) das rotas de api/function_app.py. Sem Azure e sem internet.

    python tests/test_api_fonte.py
"""
import json
import os
import sys

RAIZ = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(RAIZ, "api"))
os.environ.setdefault("COSMOS_CONNECTION_STRING", "AccountEndpoint=https://x.documents.azure.com:443/;AccountKey=eA==;")
import azure.functions as func  # noqa: E402
import function_app as fa  # noqa: E402


class ContainerFalso:
    def __init__(self):
        self.consultas = []                  # (texto, parâmetros)
        self.lidos = []
        self.docs = {"meta": {"id": "meta", "ultima_edicao": "0911", "fonte": "STJ"},
                     "meta-stf": {"id": "meta-stf", "ultima_edicao": 1238, "fonte": "STF"}}

    def query_items(self, consulta, parameters=None, enable_cross_partition_query=False):
        self.consultas.append((consulta, parameters or []))
        if "COUNT(1)" in consulta:
            return iter([3])
        if consulta.startswith("SELECT VALUE c.ramos"):
            return iter([["DIREITO CIVIL"], ["DIREITO CIVIL", "DIREITO PENAL"]])
        if consulta.startswith("SELECT VALUE c.secao"):
            return iter(["PLENÁRIO", "PLENÁRIO", "PRIMEIRA TURMA"])
        return iter([{"id": "a", "edicao": "informativo-stf-1238"}])

    def read_item(self, item, partition_key):
        self.lidos.append((item, partition_key))
        return self.docs[item]


def chamar(rota, metodo="GET", params=None, corpo=None):
    req = func.HttpRequest(method=metodo, url="/api/x", params=params or {},
                           body=json.dumps(corpo).encode() if corpo is not None else b"")
    r = getattr(fa, rota)._function.get_user_function()(req)
    return r.status_code, json.loads(r.get_body())


def novo():
    fa._container = c = ContainerFalso()
    fa._cache.clear()
    return c


def valor(params, nome):
    return next(p["value"] for p in params if p["name"] == nome)


def test_fonte_de():
    assert fa.fonte_de(None) == "stj" and fa.fonte_de("") == "stj" and fa.fonte_de(" STF ") == "stf"
    for ruim in ("tst", "stj;drop", "1"):
        try:
            fa.fonte_de(ruim)
            assert False, ruim
        except ValueError:
            pass


def test_filtro_stf_so_pega_tipo_stf():
    w, p = fa.montar_filtro([], [], "", "stf")
    assert "c.tipo = @fonte" in w and valor(p, "@fonte") == "informativo-stf"


def test_filtro_stj_pega_tudo_que_nao_e_stf_inclusive_sem_tipo():
    w, p = fa.montar_filtro([], [], "", "stj")
    assert "NOT IS_DEFINED(c.tipo) OR c.tipo != @fonte" in w and valor(p, "@fonte") == "informativo-stf"


def test_filtro_padrao_continua_stj():
    assert fa.montar_filtro(["DIREITO CIVIL"], [], "plano") == fa.montar_filtro(["DIREITO CIVIL"], [], "plano", "stj")


def test_julgados_usa_a_fonte():
    c = novo()
    s, d = chamar("julgados", params={"fonte": "stf"})
    assert s == 200 and d["total"] == 3
    assert all(valor(p, "@fonte") == "informativo-stf" for _, p in c.consultas)
    c = novo()
    chamar("julgados")
    assert all("NOT IS_DEFINED(c.tipo)" in q for q, _ in c.consultas)


def test_julgados_fonte_invalida():
    c = novo()
    s, d = chamar("julgados", params={"fonte": "tst"})
    assert s == 400 and not c.consultas


def test_lista_traz_campos_do_stf():
    c = novo()
    chamar("julgados", params={"fonte": "stf"})
    q = c.consultas[-1][0]
    for campo in ("c.tipo", "c.destaque_fonte", "c.materia", "c.legislacao", "c.repercussao_geral", "c.tema_rg"):
        assert campo in q, campo


def test_meta_por_fonte():
    c = novo()
    assert chamar("meta")[1]["fonte"] == "STJ"
    assert chamar("meta", params={"fonte": "stf"})[1]["fonte"] == "STF"
    assert [i for i, _ in c.lidos] == ["meta", "meta-stf"] and all(p == "_meta" for _, p in c.lidos)
    assert chamar("meta", params={"fonte": "x"})[0] == 400


def test_meta_stf_ainda_nao_importado():
    c = novo()
    del c.docs["meta-stf"]

    def ler(item, partition_key):
        from azure.cosmos import exceptions
        raise exceptions.CosmosResourceNotFoundError(message="x")
    c.read_item = ler
    assert chamar("meta", params={"fonte": "stf"})[0] == 404


def test_ramos_e_secoes_filtram_e_guardam_cache_por_fonte():
    c = novo()
    s, d = chamar("ramos", params={"fonte": "stf"})
    assert s == 200 and {"ramo": "DIREITO CIVIL", "total": 2} in d
    chamar("ramos", params={"fonte": "stf"})              # cache: não consulta de novo
    assert len(c.consultas) == 1 and valor(c.consultas[0][1], "@fonte") == "informativo-stf"
    chamar("ramos")                                       # outra fonte: consulta de novo
    assert len(c.consultas) == 2 and "NOT IS_DEFINED(c.tipo)" in c.consultas[1][0]
    s, d = chamar("secoes", params={"fonte": "stf"})
    assert s == 200 and {"secao": "PLENÁRIO", "total": 2} in d
    assert chamar("ramos", params={"fonte": "x"})[0] == 400 and chamar("secoes", params={"fonte": "x"})[0] == 400


def test_busca_recusa_fonte_invalida():
    novo()
    assert chamar("busca", "POST", corpo={"descricao": "uma descrição qualquer", "fonte": "tst"})[0] == 400


def test_busca_repassa_a_fonte(monkeypatch=None):
    novo()
    visto = {}

    def falso(container, descricao, where, params, chave, quem, lim, cache, teto_dia=None):
        visto.update(where=where, params=params)
        return {"itens": []}
    original = fa.busca_semantica.buscar
    fa.busca_semantica.buscar = falso
    try:
        s, _ = chamar("busca", "POST", corpo={"descricao": "uma descrição qualquer", "fonte": "stf"})
    finally:
        fa.busca_semantica.buscar = original
    assert s == 200 and "c.tipo = @fonte" in visto["where"] and valor(visto["params"], "@fonte") == "informativo-stf"


if __name__ == "__main__":
    testes = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    falhas = 0
    for nome, f in testes:
        try:
            f()
            print(f"ok   {nome}")
        except Exception as e:
            falhas += 1
            print(f"FALHOU {nome}: {type(e).__name__}: {e}")
    print(f"\n{len(testes) - falhas}/{len(testes)} testes passaram")
    sys.exit(1 if falhas else 0)
