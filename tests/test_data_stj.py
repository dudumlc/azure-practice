"""
Testa a data de julgamento do STJ: api/registro_julgado.data_do_processo, o campo nos documentos novos e
ingestao/adicionar_data_stj.py. Sem Azure e sem internet.

    python tests/test_data_stj.py
"""
import os
import sys

RAIZ = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(RAIZ, "api"))
sys.path.insert(0, os.path.join(RAIZ, "ingestao"))
import adicionar_data_stj as a  # noqa: E402
from registro_julgado import data_do_processo as d, montar_docs  # noqa: E402


def test_formatos_de_data():
    casos = {
        "AgInt na SLS 3.489-PA, Rel. Ministro Herman Benjamin, Corte Especial, por unanimidade, julgado em 11/2/2025, DJEN 17/2/2025.": "2025-02-11",
        "HC 478.310/PA, Rel. Min. Rogério Schietti, Sexta Turma, por unanimidade, 09/02/2021": "2021-02-09",
        "REsp 1-SC, Segunda Turma, por unanimidade, julgado 03/08/2021.": "2021-08-03",
        "EAREsp 1-SC, Corte Especial, julgamento em 15/09/2021.": "2021-09-15",
        "REsp 1-RS, Terceira Turma, por unanimidade, jugado em 26/10/2021.": "2021-10-26",
        "EREsp 1-PR, Primeira Seção, por unanimidade, julgado em 27.10.2021.": "2021-10-27",
        "EDCL, Corte Especial, julgado em 01/06.2022. Com pedido de vista.": "2022-06-01",
        "REsp 1-DF, Corte Especial, sessão de julgamento do dia 1º/3/2023.": "2023-03-01",
        "REsp 1-DF, Terceira Turma, por unanimidade, julgado em 1°/4/2025, DJEN 7/4/2025.": "2025-04-01",
        "REsp 1-DF, Primeira Turma, por unanimidade, julgado em 29/11/22, DJe 2/12/22.": "2022-11-29",
        "Primeira Seção, julgamento iniciado em 15/3/2023 e finalizado em 21/3/2023. (Tema 1190).": "2023-03-21",
    }
    for texto, esperado in casos.items():
        assert d(texto) == esperado, (texto, d(texto))


def test_sem_data_ou_data_de_publicacao():
    assert d("(processo não informado no informativo)") is None
    assert d("Quarta Turma, por maioria, DJ 03/08/2021.") is None          # DJ é publicação, não julgamento
    assert d("julgado em 31/02/2023") is None and d("") is None


def test_documento_novo_traz_a_data():
    bloco = {"PROCESSO": "REsp 1-SP, Rel. Ministro X, Quarta Turma, julgado em 10/10/2026.", "RAMO_DO_DIREITO": "DIREITO CIVIL",
             "SECAO": "QUARTA TURMA", "TEMA": "t", "DESTAQUE": "d", "INTEIRO_TEOR": "i", "OBS": ""}
    assert montar_docs("0911", [bloco])[0]["data_julgamento"] == "2026-10-10"
    bloco["PROCESSO"] = "(processo não informado no informativo)"
    docs = montar_docs("0911", [bloco])
    assert "data_julgamento" in docs[0] and docs[0]["data_julgamento"] is None       # o campo existe, mesmo vazio


class CosmosFalso:
    def __init__(self, docs):
        self.docs = {x["id"]: dict(x) for x in docs}
        self.patches = []

    def query_items(self, consulta, enable_cross_partition_query=False):
        return iter([{k: x.get(k) for k in ("id", "edicao", "processo")} for x in self.docs.values()
                     if "data_julgamento" not in x and x.get("tipo") != "informativo-stf"])

    def patch_item(self, item, partition_key, patch_operations):
        self.patches.append((item, partition_key, patch_operations))
        self.docs[item]["data_julgamento"] = patch_operations[0]["value"]


def test_backfill():
    c = CosmosFalso([
        {"id": "1", "edicao": "0911", "tipo": "informativo-stj", "processo": "REsp 1, Quarta Turma, julgado em 10/10/2026."},
        {"id": "2", "edicao": "0911", "tipo": "informativo-stj", "processo": "(processo não informado no informativo)"},
        {"id": "3", "edicao": "0910", "processo": "REsp 2, Terceira Turma, julgado em 3/9/2026."},                 # sem `tipo`
        {"id": "4", "edicao": "informativo-stf-1238", "tipo": "informativo-stf", "processo": "ADI 1"},             # STF: não mexe
        {"id": "5", "edicao": "0909", "tipo": "informativo-stj", "processo": "x", "data_julgamento": "2026-01-01"},  # já tem
    ])
    res = a.adicionar(c, progresso=lambda *_: None)
    assert res == {"sem_campo": 3, "com_data": 2, "sem_data": 1, "gravados": 3}
    assert c.docs["1"]["data_julgamento"] == "2026-10-10" and c.docs["2"]["data_julgamento"] is None
    assert c.docs["3"]["data_julgamento"] == "2026-09-03" and "data_julgamento" not in c.docs["4"]
    assert c.docs["5"]["data_julgamento"] == "2026-01-01"
    assert a.adicionar(c, progresso=lambda *_: None)["gravados"] == 0       # rodar de novo não faz nada


def test_backfill_dry_run():
    c = CosmosFalso([{"id": "1", "edicao": "0911", "tipo": "informativo-stj", "processo": "julgado em 10/10/2026"}])
    assert a.adicionar(c, dry_run=True, progresso=lambda *_: None)["gravados"] == 0 and not c.patches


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
