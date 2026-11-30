"""
API do buscador de jurisprudência (Azure Static Web Apps, pasta api/).

Rotas (todas GET):
  Todas aceitam fonte=stj (padrão) ou fonte=stf; qualquer outro valor devolve 400.
  /api/meta                       dados da Tela 3 (última edição, total, atualização...)
  /api/ramos                      ramos do direito com a quantidade de julgados de cada um
  /api/secoes                     seções do informativo (turmas, seções, repetitivos...) com a quantidade de cada uma
  /api/julgados                   busca com filtros (lista, sem o inteiro teor)
        ramos=DIREITO CIVIL|DIREITO PENAL   (opcional, vários = OU; separados por "|")
        secoes=QUARTA TURMA|CORTE ESPECIAL  (opcional, vários = OU; separados por "|")
        q=plano de saude                    (opcional, todas as palavras precisam aparecer)
        pagina=1  tamanho=20                (tamanho máximo 50)
  /api/julgados/{edicao}/{id}     um julgado completo, com o inteiro teor
  POST /api/busca                 busca por descrição (vetores): corpo {"descricao": "...", "ramos": [...], "secoes": [...], "fonte": "stj"|"stf"};
                                  devolve os 20 julgados mais parecidos (400 | 429 limite | 503 indisponível)
  POST /api/atualizar             roda a verificação de edições novas e responde com o resultado
                                  (200 | 409 em andamento | 429 em espera); leva até ~35 s
  GET  /api/atualizar/status      andamento e resultado da última verificação
"""
import json
import logging
import os
import time
import unicodedata
from collections import Counter

import azure.functions as func
from azure.cosmos import CosmosClient, exceptions

import busca_semantica
import verificacao

app = func.FunctionApp(http_auth_level=func.AuthLevel.ANONYMOUS)

BANCO = os.environ.get("COSMOS_DATABASE", "jurisprudencia")
CONTAINER = os.environ.get("COSMOS_CONTAINER", "acervo")
TAMANHO_MAXIMO = 50
CAMPOS_LISTA = busca_semantica.CAMPOS
# fonte (parâmetro da API) -> como achar os documentos dela e qual é o documento de controle
FONTES = {"stj": {"tipo_outro": "informativo-stf", "meta": "meta"},     # STJ = tudo o que não é do STF (inclui docs antigos sem `tipo`)
          "stf": {"tipo": "informativo-stf", "meta": "meta-stf"}}

_container = None
_cache = {}                   # nome -> {"quando": ..., "dados": ...}
CACHE_SEGUNDOS = 3600         # as listas de ramos e seções só mudam quando entra edição nova


def container():
    """Cliente criado uma vez por instância da Function (reaproveitado entre chamadas)."""
    global _container
    if _container is None:
        cliente = CosmosClient.from_connection_string(os.environ["COSMOS_CONNECTION_STRING"])
        _container = cliente.get_database_client(BANCO).get_container_client(CONTAINER)
    return _container


def normalizar(texto):
    """minúsculas e sem acento (igual ao tema_busca gravado na carga)."""
    return "".join(c for c in unicodedata.normalize("NFD", texto.lower()) if unicodedata.category(c) != "Mn")


def resposta(corpo, status=200, cabecalhos=None):
    return func.HttpResponse(json.dumps(corpo, ensure_ascii=False), status_code=status,
                             mimetype="application/json", headers={"Cache-Control": "no-store", **(cabecalhos or {})})


def fonte_de(valor):
    """'stj' (padrão quando vazio) ou 'stf'; outro valor -> ValueError (a rota responde 400)."""
    f = str(valor or "stj").strip().lower()
    if f not in FONTES:
        raise ValueError("fonte inválida")
    return f


def montar_filtro(ramos, secoes, termo, fonte="stj"):
    """-> (trecho WHERE, parâmetros). Tudo parametrizado: nada do usuário entra no texto da query."""
    condicoes, params = ['c.edicao != "_meta"'], []
    if "tipo" in FONTES[fonte]:
        condicoes.append("c.tipo = @fonte")
        params.append({"name": "@fonte", "value": FONTES[fonte]["tipo"]})
    else:
        condicoes.append("(NOT IS_DEFINED(c.tipo) OR c.tipo != @fonte)")
        params.append({"name": "@fonte", "value": FONTES[fonte]["tipo_outro"]})
    if ramos:
        ors = []
        for i, r in enumerate(ramos):
            ors.append(f"ARRAY_CONTAINS(c.ramos, @r{i})")
            params.append({"name": f"@r{i}", "value": r})
        condicoes.append("(" + " OR ".join(ors) + ")")
    if secoes:
        ors = []
        for i, sc in enumerate(secoes):
            ors.append(f"c.secao = @s{i}")
            params.append({"name": f"@s{i}", "value": sc})
        condicoes.append("(" + " OR ".join(ors) + ")")
    for i, palavra in enumerate(p for p in normalizar(termo).split() if p):
        condicoes.append(f"(CONTAINS(c.tema_busca, @t{i}) OR CONTAINS(c.destaque_busca, @t{i}))")
        params.append({"name": f"@t{i}", "value": palavra})
    return " AND ".join(condicoes), params


def inteiro(valor, padrao, minimo, maximo):
    try:
        return max(minimo, min(maximo, int(valor)))
    except (TypeError, ValueError):
        return padrao


@app.route(route="meta", methods=["GET"])
def meta(req: func.HttpRequest) -> func.HttpResponse:
    try:
        doc = container().read_item(FONTES[fonte_de(req.params.get("fonte"))]["meta"], partition_key="_meta")
        return resposta({k: v for k, v in doc.items() if not k.startswith("_")})
    except ValueError:
        return resposta({"erro": "fonte inválida"}, 400)
    except exceptions.CosmosResourceNotFoundError:
        return resposta({"erro": "base ainda sem dados"}, 404)
    except Exception:
        logging.exception("meta")
        return resposta({"erro": "falha ao consultar a base"}, 500)


def contagem_em_cache(nome, campo, fonte, extrair):
    """Conta valores de um campo percorrendo a base uma vez por hora e por fonte (GROUP BY entre partições não é aceito pelo SDK)."""
    agora = time.time()
    chave = f"{nome}:{fonte}"
    item = _cache.get(chave)
    if item is None or agora - item["quando"] > CACHE_SEGUNDOS:
        where, params = montar_filtro([], [], "", fonte)
        valores = container().query_items(f"SELECT VALUE c.{campo} FROM c WHERE {where}", parameters=params,
                                          enable_cross_partition_query=True)
        contagem = Counter(v for lista in valores for v in extrair(lista) if v)
        item = {"quando": agora, "dados": [{"nome": k, "total": n} for k, n in sorted(contagem.items())]}
        _cache[chave] = item
    return item["dados"]


@app.route(route="ramos", methods=["GET"])
def ramos(req: func.HttpRequest) -> func.HttpResponse:
    try:
        dados = contagem_em_cache("ramos", "ramos", fonte_de(req.params.get("fonte")), lambda lista: lista)
        return resposta([{"ramo": d["nome"], "total": d["total"]} for d in dados])
    except ValueError:
        return resposta({"erro": "fonte inválida"}, 400)
    except Exception:
        logging.exception("ramos")
        return resposta({"erro": "falha ao consultar a base"}, 500)


@app.route(route="secoes", methods=["GET"])
def secoes(req: func.HttpRequest) -> func.HttpResponse:
    try:
        dados = contagem_em_cache("secoes", "secao", fonte_de(req.params.get("fonte")), lambda v: [v])
        return resposta([{"secao": d["nome"], "total": d["total"]} for d in dados])
    except ValueError:
        return resposta({"erro": "fonte inválida"}, 400)
    except Exception:
        logging.exception("secoes")
        return resposta({"erro": "falha ao consultar a base"}, 500)


@app.route(route="julgados", methods=["GET"])
def julgados(req: func.HttpRequest) -> func.HttpResponse:
    try:
        ramos_sel = [r.strip() for r in req.params.get("ramos", "").split("|") if r.strip()]
        secoes_sel = [x.strip() for x in req.params.get("secoes", "").split("|") if x.strip()]
        termo = req.params.get("q", "").strip()[:200]
        tamanho = inteiro(req.params.get("tamanho"), 20, 1, TAMANHO_MAXIMO)
        pagina = inteiro(req.params.get("pagina"), 1, 1, 10_000)

        where, params = montar_filtro(ramos_sel, secoes_sel, termo, fonte_de(req.params.get("fonte")))
        c = container()
        total = next(iter(c.query_items(f"SELECT VALUE COUNT(1) FROM c WHERE {where}",
                                        parameters=params, enable_cross_partition_query=True)), 0)
        itens = list(c.query_items(
            f"SELECT {CAMPOS_LISTA} FROM c WHERE {where} ORDER BY c.edicao DESC OFFSET @o LIMIT @l",
            parameters=params + [{"name": "@o", "value": (pagina - 1) * tamanho}, {"name": "@l", "value": tamanho}],
            enable_cross_partition_query=True))
        return resposta({"total": total, "pagina": pagina, "tamanho": tamanho, "itens": itens})
    except ValueError:
        return resposta({"erro": "fonte inválida"}, 400)
    except Exception:
        logging.exception("julgados")
        return resposta({"erro": "falha ao consultar a base"}, 500)


@app.route(route="julgados/{edicao}/{id}", methods=["GET"])
def julgado(req: func.HttpRequest) -> func.HttpResponse:
    try:
        doc = container().read_item(req.route_params["id"], partition_key=req.route_params["edicao"])
        for campo in [k for k in doc if k.startswith("_")]:
            del doc[campo]
        return resposta(doc)
    except exceptions.CosmosResourceNotFoundError:
        return resposta({"erro": "julgado não encontrado"}, 404)
    except Exception:
        logging.exception("julgado")
        return resposta({"erro": "falha ao consultar a base"}, 500)


_limite_pessoa = busca_semantica.LimitePorPessoa()
_cache_vetores = busca_semantica.CacheDeVetores()
BUSCAS_POR_DIA = int(os.environ.get("BUSCAS_POR_DIA", busca_semantica.BUSCAS_POR_DIA))


def quem_pediu(req):
    """IP de quem fez o pedido (o Static Web App manda no cabeçalho x-forwarded-for, às vezes com a porta)."""
    ip = req.headers.get("x-forwarded-for", "").split(",")[0].strip()
    return ip.rsplit(":", 1)[0] if ip.count(":") == 1 else (ip or "desconhecido")


def lista_de_textos(valor, maximo=20):
    return [str(v).strip()[:120] for v in valor[:maximo] if str(v).strip()] if isinstance(valor, list) else []


@app.route(route="busca", methods=["POST"])
def busca(req: func.HttpRequest) -> func.HttpResponse:
    try:
        try:
            corpo = req.get_json()
        except ValueError:
            corpo = None
        if not isinstance(corpo, dict):
            return resposta({"erro": "Pedido inválido."}, 400)
        try:
            fonte = fonte_de(corpo.get("fonte"))
        except ValueError:
            return resposta({"erro": "Pedido inválido."}, 400)
        where, params = montar_filtro(lista_de_textos(corpo.get("ramos")), lista_de_textos(corpo.get("secoes")), "", fonte)
        dados = busca_semantica.buscar(container(), corpo.get("descricao"), where, params,
                                       os.environ.get("GEMINI_API_KEY"), quem_pediu(req),
                                       _limite_pessoa, _cache_vetores, teto_dia=BUSCAS_POR_DIA)
        return resposta(dados)
    except busca_semantica.BuscaRecusada as erro:
        cab = {"Retry-After": str(erro.depois_s)} if erro.depois_s else None
        return resposta({"erro": erro.mensagem}, erro.status, cab)
    except Exception:
        logging.exception("busca")
        return resposta({"erro": busca_semantica.MSG_INDISPONIVEL}, 500)


ORCAMENTO_S = float(os.environ.get("ORCAMENTO_ATUALIZACAO_S", "35"))   # a API do Static Web App corta em ~45 s


def executar():
    """Roda a atualização dentro desta requisição, parando antes do limite de tempo (estado "parcial")."""
    from job import executar_job          # importado aqui: pdfplumber só carrega quando alguém aperta o botão
    return executar_job(container(), orcamento_s=ORCAMENTO_S)


@app.route(route="atualizar", methods=["POST"])
def atualizar(req: func.HttpRequest) -> func.HttpResponse:
    try:
        status, corpo = verificacao.solicitar_verificacao(container(), executar)
        return resposta(corpo, status)
    except Exception:
        logging.exception("atualizar")
        return resposta({"erro": "não foi possível concluir a verificação"}, 500)


@app.route(route="atualizar/status", methods=["GET"])
def atualizar_status(req: func.HttpRequest) -> func.HttpResponse:
    try:
        return resposta(verificacao.estado_da_verificacao(container()))
    except Exception:
        logging.exception("atualizar_status")
        return resposta({"erro": "falha ao consultar a base"}, 500)