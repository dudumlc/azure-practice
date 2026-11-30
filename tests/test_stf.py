"""
Testa api/registro_stf.py e ingestao/importar_informativos_stf.py. Sem Azure e sem internet.

    python tests/test_stf.py
"""
import os
import sys
import tempfile
from datetime import datetime

RAIZ = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(RAIZ, "api"))
sys.path.insert(0, os.path.join(RAIZ, "ingestao"))
import ajustar_secao_stf as aj  # noqa: E402
import importar_informativos_stf as imp  # noqa: E402
import registro_stf as r  # noqa: E402
from embeddings import texto_do_julgado  # noqa: E402


def linha(**campos):
    base = {"Informativo": "1238", "Classe Processo": "ADI", "Número Processo": "4188", "UF": "RJ",
            "Data Julgamento": datetime(2026, 11, 10, 3, 0), "Relator": "MIN. NUNES MARQUES",
            "Órgão Julgador": "Plenário", "Tipo Julgamento": "Virtual", "Título": "Sigilo de dados cadastrais",
            "Resumo": "É constitucional a lei estadual.", "Notícia": "Corpo da notícia.",
            "Notícia completa": "É constitucional a lei estadual.\nCorpo da notícia.",
            "Ramo Direito": "Direito Constitucional;Direito Administrativo", "Matéria": "Competência; Sigilo",
            "Repercussão Geral": "Não", "Legislação": "Lei nº 5.061/2007."}
    base.update(campos)
    return base


class CosmosFalso:
    def __init__(self, existentes=()):
        self.docs = {i: {"id": i} for i in existentes}
        self.criados = []

    def query_items(self, consulta, parameters=None, enable_cross_partition_query=False):
        return iter(list(self.docs))

    def create_item(self, doc):
        self.docs[doc["id"]] = doc
        self.criados.append(doc)

    def upsert_item(self, doc):
        self.docs[doc["id"]] = doc


def test_documento_basico():
    docs, ign = r.montar_docs([linha()])
    d = docs[0]
    assert ign == 0 and len(docs) == 1
    assert d["edicao"] == "informativo-stf-1238" and d["tipo"] == "informativo-stf"
    assert d["processo_principal"] == "ADI 4.188/RJ"
    assert d["processo"] == "ADI 4.188/RJ, Rel. Min. Nunes Marques, Plenário (Virtual), julgado em 10/11/2026."
    assert d["ramos"] == ["DIREITO CONSTITUCIONAL", "DIREITO ADMINISTRATIVO"]
    assert d["secao"] == "PLENÁRIO" and d["data_julgamento"] == "2026-11-10"
    assert d["tema_busca"] == "sigilo de dados cadastrais" and d["materia"] == ["Competência", "Sigilo"]
    assert d["link"].endswith("informativo1238.htm") and d["resumo_ia"] is None and d["obs"] == []
    assert d["destaque_fonte"] == "resumo" and d["repercussao_geral"] is False and d["tema_rg"] is None


def test_edicao_ordena_como_numero():
    assert sorted(r.edicao_do_numero(n) for n in (999, 1000, 99, 1238)) == [
        "informativo-stf-0099", "informativo-stf-0999", "informativo-stf-1000", "informativo-stf-1238"]
    assert r.numero_da_edicao("informativo-stf-0099") == 99


def test_nao_colide_com_edicao_do_stj():
    assert r.edicao_do_numero(911) != "0911"      # o STJ usa "0911" como edição


def test_destaque_resumo_e_tese():
    d = r.montar_docs([linha(**{"Tese Julgado": "Tese X."})])[0][0]
    assert d["destaque"] == "É constitucional a lei estadual.\n\nTese fixada: Tese X." and d["destaque_fonte"] == "resumo+tese"
    d = r.montar_docs([linha(**{"Resumo": None, "Tese Julgado": "Tese X."})])[0][0]
    assert d["destaque"] == "Tese fixada: Tese X." and d["destaque_fonte"] == "tese"


def test_destaque_antigo_vem_da_noticia():
    longa = "Primeira frase longa. " * 60
    d = r.montar_docs([linha(**{"Resumo": None, "Notícia completa": longa, "Notícia": longa})])[0][0]
    assert d["destaque_fonte"] == "noticia" and len(d["destaque"]) <= r.TRECHO_MAX and d["destaque"].endswith(".")
    assert d["inteiro_teor"] == longa.strip()
    assert d["destaque"].strip() and texto_do_julgado(d)      # há o que vetorizar


def test_trecho_sem_ponto_corta_em_palavra():
    t = r.trecho_inicial("palavra " * 200)
    assert t.endswith("…") and len(t) <= r.TRECHO_MAX + 1 and not t[:-1].endswith(" ")


def test_ids_estaveis_e_repetidos():
    a, _ = r.montar_docs([linha(), linha(**{"Título": "Outro tema do mesmo processo"})])
    assert a[0]["id"] != a[1]["id"]
    b, _ = r.montar_docs([linha(), linha(**{"Título": "Outro tema do mesmo processo"})])
    assert [d["id"] for d in a] == [d["id"] for d in b]
    c, _ = r.montar_docs([linha(**{"Informativo": "1239"})])
    assert c[0]["id"] != a[0]["id"]


def test_incidente_entra_no_processo():
    d = r.montar_docs([linha(**{"Classe Processo": "HC", "Número Processo": "193726", "Incidente Julgamento": "AgR-AgR", "UF": "DF"})])[0][0]
    assert d["processo_principal"] == "HC 193.726 AgR-AgR/DF"


def test_redator_e_nomes():
    d = r.montar_docs([linha(**{"Relator": "MIN. CÁRMEN LÚCIA", "Redator Acórdão": "MIN. ALEXANDRE DE MORAES"})])[0][0]
    assert "Rel. Min. Cármen Lúcia, red. do acórdão Min. Alexandre de Moraes" in d["processo"]
    assert d["redator"] == "Min. Alexandre de Moraes"


def test_data_invalida_e_texto_de_data():
    assert r.data_iso("2026-11-10 03:00:00") == "2026-11-10"
    assert r.data_iso("sem data") is None and r.data_iso("2026-13-45") is None and r.data_iso(None) is None
    d = r.montar_docs([linha(**{"Data Julgamento": None})])[0][0]
    assert d["data_julgamento"] is None and "julgado em" not in d["processo"]


def test_linhas_sem_conteudo_sao_ignoradas():
    docs, ign = r.montar_docs([linha(), {"Informativo": None}, linha(**{"Título": None, "Notícia": None, "Notícia completa": None})])
    assert len(docs) == 1 and ign == 2


def test_repercussao_geral():
    d = r.montar_docs([linha(**{"Repercussão Geral": "Sim", "Tema RG": "1308"})])[0][0]
    assert d["repercussao_geral"] is True and d["tema_rg"] == 1308


def test_meta_stf():
    docs, _ = r.montar_docs([linha(), linha(**{"Informativo": "1200"})])
    m = r.montar_meta_stf(docs)
    assert m["id"] == "meta-stf" and m["edicao"] == "_meta" and m["ultima_edicao"] == 1238
    assert m["total_edicoes"] == 2 and m["total_julgados"] == 2


def test_importar_so_cria_o_que_falta():
    docs, _ = r.montar_docs([linha(), linha(**{"Informativo": "1239"})])
    c = CosmosFalso(existentes=[docs[0]["id"]])
    res = imp.importar(c, docs, progresso=lambda *_: None)
    assert res == {"ja_existiam": 1, "criados": 1}
    assert [d["id"] for d in c.criados] == [docs[1]["id"]] and "meta-stf" in c.docs


def test_importar_dry_run_nao_grava():
    docs, _ = r.montar_docs([linha()])
    c = CosmosFalso()
    res = imp.importar(c, docs, dry_run=True, progresso=lambda *_: None)
    assert res["criados"] == 0 and not c.criados and "meta-stf" not in c.docs


def test_desde():
    docs, _ = r.montar_docs([linha(), linha(**{"Informativo": "999"})])
    assert [d["edicao"] for d in imp.so_desde(docs, 1000)] == ["informativo-stf-1238"]


class CosmosComDocs:
    def __init__(self, docs):
        self.docs = {d["id"]: dict(d) for d in docs}
        self.patches = []

    def query_items(self, consulta, parameters=None, enable_cross_partition_query=False):
        return iter([dict(d) for d in self.docs.values()])

    def patch_item(self, item, partition_key, patch_operations):
        self.patches.append((item, partition_key, patch_operations))
        for op in patch_operations:
            self.docs[item][op["path"].lstrip("/")] = op["value"]


def test_ajuste_de_secao_so_mexe_no_que_precisa():
    c = CosmosComDocs([{"id": "1", "edicao": "informativo-stf-1238", "secao": "Plenário"},
                       {"id": "2", "edicao": "informativo-stf-1238", "secao": "PRIMEIRA TURMA"},
                       {"id": "3", "edicao": "informativo-stf-1237", "secao": "Segunda Turma"}])
    res = aj.ajustar(c, progresso=lambda *_: None)
    assert res == {"total": 3, "a_ajustar": 2, "ajustados": 2}
    assert {i: d["secao"] for i, d in c.docs.items()} == {"1": "PLENÁRIO", "2": "PRIMEIRA TURMA", "3": "SEGUNDA TURMA"}
    assert c.patches[0] == ("1", "informativo-stf-1238", [{"op": "replace", "path": "/secao", "value": "PLENÁRIO"}])
    assert aj.ajustar(c, progresso=lambda *_: None)["ajustados"] == 0        # rodar de novo não faz nada


def test_ajuste_de_secao_dry_run_nao_grava():
    c = CosmosComDocs([{"id": "1", "edicao": "informativo-stf-1238", "secao": "Plenário"}])
    res = aj.ajustar(c, dry_run=True, progresso=lambda *_: None)
    assert res["a_ajustar"] == 1 and res["ajustados"] == 0 and not c.patches


def test_ler_planilha_de_verdade():
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.append(["Informativo", "Classe Processo", "Número Processo", "Título", "Data Julgamento"])
    ws.append([1238, "ADI", 4188, "Tema", datetime(2026, 11, 10, 3, 0)])
    ws.append([None, None, None, None, None])
    with tempfile.TemporaryDirectory() as pasta:
        caminho = os.path.join(pasta, "x.xlsx")
        wb.save(caminho)
        linhas = imp.ler_planilha(caminho)
    assert len(linhas) == 1
    d = r.montar_docs(linhas)[0][0]
    assert d["edicao"] == "informativo-stf-1238" and d["processo_principal"] == "ADI 4.188" and d["data_julgamento"] == "2026-11-10"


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
