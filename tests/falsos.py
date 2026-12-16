"""Peças de mentira compartilhadas pelos testes da atualização (Cosmos em memória, sessão HTTP, planilha)."""
import io
from datetime import datetime

CABECALHO = ["Informativo", "Classe Processo", "Número Processo", "Incidente Julgamento", "UF", "Observação",
             "Data Julgamento", "Relator", "Redator Acórdão", "Órgão Julgador", "Tipo Julgamento",
             "Situação Julgamento", "Título", "Tese Julgado", "Resumo", "Notícia", "Ramo Direito", "Matéria",
             "Repercussão Geral", "Tema RG", "Legislação", "ODS ONU 2030", "Covid-19", "Notícia completa"]


def linha(**campos):
    base = {"Informativo": "1238", "Classe Processo": "ADI", "Número Processo": "4188", "UF": "RJ",
            "Data Julgamento": datetime(2026, 11, 10, 3, 0), "Relator": "MIN. NUNES MARQUES",
            "Órgão Julgador": "Plenário", "Tipo Julgamento": "Virtual", "Título": "Sigilo de dados cadastrais",
            "Resumo": "É constitucional a lei estadual.", "Notícia": "Corpo da notícia.",
            "Notícia completa": "É constitucional a lei estadual.\nCorpo da notícia.",
            "Ramo Direito": "Direito Constitucional", "Matéria": "Sigilo", "Repercussão Geral": "Não",
            "Legislação": "Lei nº 5.061/2007."}
    base.update(campos)
    return base


def xlsx(linhas):
    """Planilha de verdade (bytes) com o cabeçalho do STF."""
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.append(CABECALHO)
    for l in linhas:
        ws.append([l.get(c) for c in CABECALHO])
    saida = io.BytesIO()
    wb.save(saida)
    return saida.getvalue()


class NaoEncontrado(Exception):
    pass


NaoEncontrado.__name__ = "CosmosResourceNotFoundError"


class JaExiste(Exception):
    pass


JaExiste.__name__ = "CosmosResourceExistsError"


class ContainerFalso:
    """Só o que atualizar_stf.py, vetores.py e atualizacao.py usam do container do Cosmos."""
    def __init__(self):
        self.docs = {}
        self.criados = []
        self.patches = []

    def read_item(self, id, partition_key):
        if (partition_key, id) not in self.docs:
            raise NaoEncontrado()
        return dict(self.docs[(partition_key, id)])

    def upsert_item(self, doc):
        self.docs[(doc["edicao"], doc["id"])] = dict(doc)

    def create_item(self, doc):
        chave = (doc["edicao"], doc["id"])
        if chave in self.docs:
            raise JaExiste()
        self.docs[chave] = dict(doc)
        self.criados.append(doc)

    def patch_item(self, item, partition_key, patch_operations):
        d = self.docs[(partition_key, item)]
        for op in patch_operations:
            assert op["op"] == "add"
            d[op["path"].lstrip("/")] = op["value"]
        self.patches.append((partition_key, item))

    def query_items(self, query, parameters=None, partition_key=None, enable_cross_partition_query=False):
        e = {p["name"]: p["value"] for p in parameters or []}.get("@e")
        if query.startswith("SELECT VALUE c.id FROM c WHERE c.edicao = @e"):
            return [i for (ed, i) in self.docs if ed == e]
        if "NOT IS_DEFINED(c.embedding)" in query:
            return [{k: d.get(k) for k in ("id", "edicao", "tema", "destaque")}
                    for (ed, _), d in self.docs.items() if ed == e and "embedding" not in d]
        raise AssertionError(query)

    def doc(self, edicao, id):
        return self.docs[(edicao, id)]


class Resposta:
    def __init__(self, status=200, cabecalhos=None, corpo=b""):
        self.status_code, self.headers, self._corpo = status, cabecalhos or {}, corpo
        self.fechada = False

    def iter_content(self, tamanho):
        for i in range(0, len(self._corpo), tamanho):
            yield self._corpo[i:i + tamanho]

    def close(self):
        self.fechada = True


class SessaoFalsa:
    """HEAD e GET da planilha. `etag` muda quando a planilha muda."""
    def __init__(self, conteudo=b"", etag='"v1"', status_head=200, status_get=200):
        self.conteudo, self.etag, self.status_head, self.status_get = conteudo, etag, status_head, status_get
        self.chamadas = []

    def head(self, url, **kw):
        self.chamadas.append("HEAD")
        return Resposta(self.status_head, {"ETag": self.etag, "Content-Length": str(len(self.conteudo))})

    def get(self, url, **kw):
        self.chamadas.append("GET")
        return Resposta(self.status_get, {"ETag": self.etag, "Content-Length": str(len(self.conteudo))}, self.conteudo)


def base_stf(ultima=1238, total=100):
    c = ContainerFalso()
    c.upsert_item({"id": "meta-stf", "edicao": "_meta", "tipo": "meta-stf", "ultima_edicao": ultima, "total_edicoes": 10,
                   "total_julgados": total, "ultima_verificacao": "2020-01-01T00:00:00+00:00"})
    return c
