"""
Testa api/facetas.py (filtros em cascata) e as rotas /filtros, /julgados, /busca e /meta de api/function_app.py.
Sem Azure e sem internet.

    python tests/test_filtros.py
"""
import json
import os
import sys

RAIZ = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(RAIZ, "api"))
os.environ.setdefault("COSMOS_CONNECTION_STRING", "AccountEndpoint=https://x.documents.azure.com:443/;AccountKey=eA==;")
import azure.functions as func  # noqa: E402
import facetas as f  # noqa: E402
import function_app as fa  # noqa: E402

DOCS = [
    {"tipo": "informativo-stj", "ramos": ["DIREITO CIVIL"], "secao": "QUARTA TURMA"},
    {"tipo": "informativo-stj", "ramos": ["DIREITO PENAL", "DIREITO PROCESSUAL PENAL"], "secao": "PRIMEIRA TURMA"},
    {"ramos": ["DIREITO PENAL"], "secao": "SEXTA TURMA"},                                      # STJ antigo, sem `tipo`
    {"tipo": "informativo-stf", "ramos": ["DIREITO PENAL"], "secao": "PRIMEIRA TURMA"},
    {"tipo": "informativo-stf", "ramos": ["DIREITO CONSTITUCIONAL"], "secao": "PLENÁRIO"},
    {"tipo": "informativo-stf", "ramos": [], "secao": "PLENÁRIO"},                             # sem ramo
]
INDICE = [f.registro(d) for d in DOCS]


def totais(lista):
    return {i["valor"]: i["total"] for i in lista}


# ---------- facetas ----------
def test_sem_nada_marcado_conta_tudo():
    r = f.calcular(INDICE)
    assert totais(r["tribunais"]) == {"stj": 3, "stf": 3}
    assert totais(r["ramos"])["DIREITO PENAL"] == 3 and totais(r["ramos"])["DIREITO CIVIL"] == 1
    assert totais(r["secoes"]) == {"QUARTA TURMA": 1, "PRIMEIRA TURMA": 2, "SEXTA TURMA": 1, "PLENÁRIO": 2}


def test_tribunal_restringe_ramos_e_secoes():
    r = f.calcular(INDICE, tribunais=["stf"])
    assert totais(r["ramos"]) == {"DIREITO PENAL": 1, "DIREITO CONSTITUCIONAL": 1}
    assert totais(r["secoes"]) == {"PRIMEIRA TURMA": 1, "PLENÁRIO": 2}
    assert totais(r["tribunais"]) == {"stj": 3, "stf": 3}             # o próprio filtro não se restringe


def test_ramo_restringe_secoes_e_tribunais():
    r = f.calcular(INDICE, ramos=["DIREITO PENAL"])
    assert totais(r["secoes"]) == {"PRIMEIRA TURMA": 2, "SEXTA TURMA": 1}
    assert totais(r["tribunais"]) == {"stj": 2, "stf": 1}
    assert "DIREITO CONSTITUCIONAL" in totais(r["ramos"])             # opções do próprio filtro continuam


def test_primeira_turma_junta_os_dois_tribunais():
    r = f.calcular(INDICE, secoes=["PRIMEIRA TURMA"])
    assert totais(r["tribunais"]) == {"stj": 1, "stf": 1}
    assert totais(r["ramos"]) == {"DIREITO PENAL": 2, "DIREITO PROCESSUAL PENAL": 1}


def test_combinacao_e_sem_resultado():
    r = f.calcular(INDICE, tribunais=["stj"], ramos=["DIREITO CIVIL"], secoes=["PLENÁRIO"])
    assert r["tribunais"] == [] and r["ramos"] == [] and totais(r["secoes"]) == {"QUARTA TURMA": 1}


def test_os_dois_tribunais_marcados_valem_como_nenhum():
    assert f.calcular(INDICE, tribunais=["stj", "stf"]) == f.calcular(INDICE)


# ---------- rotas ----------
class ContainerFalso:
    def __init__(self):
        self.consultas, self.lidos = [], []
        self.docs = {"meta": {"id": "meta", "fonte": "STJ"}, "meta-stf": {"id": "meta-stf", "fonte": "STF"}}

    def query_items(self, consulta, parameters=None, enable_cross_partition_query=False):
        self.consultas.append((consulta, parameters or []))
        if consulta.startswith("SELECT c.tipo, c.ramos, c.secao"):
            return iter(DOCS)
        if "COUNT(1)" in consulta:
            return iter([3])
        return iter([{"id": "a", "edicao": "informativo-stf-1238", "data_julgamento": "2026-11-10"}])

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


def test_tribunais_de():
    assert fa.tribunais_de(None) == [] and fa.tribunais_de("") == [] and fa.tribunais_de("stj|STF") == ["stj", "stf"]
    assert fa.tribunais_de(["stf", "stf"]) == ["stf"]
    for ruim in ("tst", "stj|x", "stj;drop"):
        try:
            fa.tribunais_de(ruim)
            assert False, ruim
        except ValueError:
            pass


def test_filtro_um_so_tribunal():
    w, p = fa.montar_filtro([], [], "", ["stf"])
    assert "c.tipo = @tipo" in w and valor(p, "@tipo") == "informativo-stf"
    w, p = fa.montar_filtro([], [], "", ["stj"])
    assert "NOT IS_DEFINED(c.tipo) OR c.tipo != @tipo" in w and valor(p, "@tipo") == "informativo-stf"


def test_filtro_dois_ou_nenhum_tribunal_nao_restringe():
    for t in ([], ["stj", "stf"]):
        w, p = fa.montar_filtro([], [], "", t)
        assert "@tipo" not in w and not p
    assert fa.montar_filtro(["DIREITO CIVIL"], [], "plano") == fa.montar_filtro(["DIREITO CIVIL"], [], "plano", [])


def test_rota_filtros_em_cascata_e_cache():
    c = novo()
    s, d = chamar("filtros", params={"tribunais": "stf"})
    assert s == 200 and totais(d["ramos"]) == {"DIREITO PENAL": 1, "DIREITO CONSTITUCIONAL": 1}
    s, d = chamar("filtros", params={"ramos": "DIREITO PENAL"})
    assert totais(d["tribunais"]) == {"stj": 2, "stf": 1}
    assert len(c.consultas) == 1                                       # a base é lida uma vez; o resto é em memória
    assert chamar("filtros", params={"tribunais": "tst"})[0] == 400


def test_julgados_ordena_por_data_e_filtra_tribunal():
    c = novo()
    s, d = chamar("julgados", params={"tribunais": "stf", "ramos": "DIREITO PENAL|DIREITO CIVIL"})
    assert s == 200 and d["total"] == 3
    q = c.consultas[-1][0]
    assert "ORDER BY c.data_julgamento DESC" in q and "c.edicao DESC" not in q
    assert "c.data_julgamento" in q.split("FROM")[0]                    # a data vai na lista
    assert all(valor(p, "@tipo") == "informativo-stf" for _, p in c.consultas)


def test_julgados_sem_tribunal_traz_os_dois():
    c = novo()
    chamar("julgados")
    assert all("@tipo" not in q for q, _ in c.consultas)


def test_julgados_tribunal_invalido():
    c = novo()
    assert chamar("julgados", params={"tribunais": "tst"})[0] == 400 and not c.consultas


def test_lista_traz_campos_do_stf():
    c = novo()
    chamar("julgados")
    q = c.consultas[-1][0]
    for campo in ("c.tipo", "c.destaque_fonte", "c.materia", "c.legislacao", "c.repercussao_geral", "c.tema_rg"):
        assert campo in q, campo


def test_meta_por_fonte():
    c = novo()
    assert chamar("meta")[1]["fonte"] == "STJ" and chamar("meta", params={"fonte": "stf"})[1]["fonte"] == "STF"
    assert [i for i, _ in c.lidos] == ["meta", "meta-stf"] and chamar("meta", params={"fonte": "x"})[0] == 400


def test_busca_sem_filtro_pega_os_dois_tribunais():
    novo()
    visto = {}

    def falso(container, descricao, where, params, chave, quem, lim, cache, teto_dia=None):
        visto.update(where=where, params=params)
        return {"itens": []}
    original = fa.busca_semantica.buscar
    fa.busca_semantica.buscar = falso
    try:
        s, _ = chamar("busca", "POST", corpo={"descricao": "uma descrição qualquer"})
    finally:
        fa.busca_semantica.buscar = original
    assert s == 200 and "@tipo" not in visto["where"] and visto["where"] == 'c.edicao != "_meta"'


def test_busca_recusa_tribunal_invalido():
    novo()
    assert chamar("busca", "POST", corpo={"descricao": "uma descrição qualquer", "tribunais": ["tst"]})[0] == 400


if __name__ == "__main__":
    testes = [(n, fn) for n, fn in sorted(globals().items()) if n.startswith("test_") and callable(fn)]
    falhas = 0
    for nome, fn in testes:
        try:
            fn()
            print(f"ok   {nome}")
        except Exception as e:
            falhas += 1
            print(f"FALHOU {nome}: {type(e).__name__}: {e}")
    print(f"\n{len(testes) - falhas}/{len(testes)} testes passaram")
    sys.exit(1 if falhas else 0)
