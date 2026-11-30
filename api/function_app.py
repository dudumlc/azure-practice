"""
API do buscador de jurisprudência (Azure Static Web Apps, pasta api/).

Rotas:
  GET  /api/meta                  dados da Tela 3 (última edição, total, atualização...); fonte=stj (padrão) ou stf
  GET  /api/filtros               opções dos filtros (tribunal, ramo, seção/órgão) com a quantidade de cada uma, já
                                  considerando o que está marcado nos outros filtros (filtros em cascata)
        tribunais=stj|stf  ramos=DIREITO CIVIL|DIREITO PENAL  secoes=QUARTA TURMA|PLENÁRIO   (todos opcionais)
  GET  /api/julgados              busca com filtros (lista, sem o inteiro teor), do mais recente para o mais antigo
        tribunais=stj|stf                   (opcional, vazio = os dois)
        ramos=DIREITO CIVIL|DIREITO PENAL   (opcional, vários = OU; separados por "|")
        secoes=QUARTA TURMA|PLENÁRIO        (opcional, vários = OU; separados por "|")
        q=plano de saude                    (opcional, todas as palavras precisam aparecer)
        pagina=1  tamanho=20                (tamanho máximo 50)
  GET  /api/julgados/{edicao}/{id}  um julgado completo, com o inteiro teor
  POST /api/busca                 busca por descrição (vetores), nos dois tribunais: corpo {"descricao": "..."};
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
import facetas
import verificacao

app = func.FunctionApp(http_auth_level=func.AuthLevel.ANONYMOUS)

BANCO = os.environ.get("COSMOS_DATABASE", "jurisprudencia")
CONTAINER = os.environ.get("COSMOS_CONTAINER", "acervo")
TAMANHO_MAXIMO = 50
CAMPOS_LISTA = busca_semantica.CAMPOS
# documento de controle (Tela 3) de cada tribunal
METAS = {"stj": "meta", "stf": "meta-stf"}
TRIBUNAIS = tuple(METAS)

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
    if f not in METAS:
        raise ValueError("fonte inválida")
    return f


def tribunais_de(valor):
    """Lista de tribunais marcados ('stj', 'stf'); vazio = todos. Valor desconhecido -> ValueError (400)."""
    itens = valor if isinstance(valor, list) else str(valor or "").split("|")
    marcados = []
    for t in (str(i).strip().lower() for i in itens):
        if not t:
            continue
        if t not in TRIBUNAIS:
            raise ValueError("tribunal inválido")
        if t not in marcados:
            marcados.append(t)
    return marcados


def montar_filtro(ramos, secoes, termo, tribunais=()):
    """-> (trecho WHERE, parâmetros). Tudo parametrizado: nada do usuário entra no texto da query."""
    condicoes, params = ['c.edicao != "_meta"'], []
    if len(set(tribunais)) == 1:                       # os dois marcados (ou nenhum) = sem restrição
        if "stf" in tribunais:
            condicoes.append("c.tipo = @tipo")
        else:                                          # STJ = tudo o que não é do STF (inclui docs antigos sem `tipo`)
            condicoes.append("(NOT IS_DEFINED(c.tipo) OR c.tipo != @tipo)")
        params.append({"name": "@tipo", "value": facetas.TIPO_STF})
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
        doc = container().read_item(METAS[fonte_de(req.params.get("fonte"))], partition_key="_meta")
        return resposta({k: v for k, v in doc.items() if not k.startswith("_")})
    except ValueError:
        return resposta({"erro": "fonte inválida"}, 400)
    except exceptions.CosmosResourceNotFoundError:
        return resposta({"erro": "base ainda sem dados"}, 404)
    except Exception:
        logging.exception("meta")
        return resposta({"erro": "falha ao consultar a base"}, 500)


def indice_de_filtros():
    """Tribunal, ramos e seção de todos os julgados, lidos uma vez por hora (a base é pequena; as opções dos filtros
    são calculadas em memória a cada clique, sem consultar o Cosmos de novo)."""
    agora = time.time()
    item = _cache.get("indice")
    if item is None or agora - item["quando"] > CACHE_SEGUNDOS:
        docs = container().query_items('SELECT c.tipo, c.ramos, c.secao FROM c WHERE c.edicao != "_meta"',
                                       enable_cross_partition_query=True)
        item = {"quando": agora, "dados": [facetas.registro(d) for d in docs]}
        _cache["indice"] = item
    return item["dados"]


def lista_da_url(valor):
    return [x.strip() for x in (valor or "").split("|") if x.strip()]


@app.route(route="filtros", methods=["GET"])
def filtros(req: func.HttpRequest) -> func.HttpResponse:
    try:
        tribunais = tribunais_de(req.params.get("tribunais"))
        return resposta(facetas.calcular(indice_de_filtros(), tribunais, lista_da_url(req.params.get("ramos")),
                                         lista_da_url(req.params.get("secoes"))))
    except ValueError:
        return resposta({"erro": "tribunal inválido"}, 400)
    except Exception:
        logging.exception("filtros")
        return resposta({"erro": "falha ao consultar a base"}, 500)


@app.route(route="julgados", methods=["GET"])
def julgados(req: func.HttpRequest) -> func.HttpResponse:
    try:
        ramos_sel = lista_da_url(req.params.get("ramos"))
        secoes_sel = lista_da_url(req.params.get("secoes"))
        termo = req.params.get("q", "").strip()[:200]
        tamanho = inteiro(req.params.get("tamanho"), 20, 1, TAMANHO_MAXIMO)
        pagina = inteiro(req.params.get("pagina"), 1, 1, 10_000)

        where, params = montar_filtro(ramos_sel, secoes_sel, termo, tribunais_de(req.params.get("tribunais")))
        c = container()
        total = next(iter(c.query_items(f"SELECT VALUE COUNT(1) FROM c WHERE {where}",
                                        parameters=params, enable_cross_partition_query=True)), 0)
        itens = list(c.query_items(
            f"SELECT {CAMPOS_LISTA} FROM c WHERE {where} ORDER BY c.data_julgamento DESC OFFSET @o LIMIT @l",
            parameters=params + [{"name": "@o", "value": (pagina - 1) * tamanho}, {"name": "@l", "value": tamanho}],
            enable_cross_partition_query=True))
        return resposta({"total": total, "pagina": pagina, "tamanho": tamanho, "itens": itens})
    except ValueError:
        return resposta({"erro": "tribunal inválido"}, 400)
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
            tribunais = tribunais_de(lista_de_textos(corpo.get("tribunais")))
        except ValueError:
            return resposta({"erro": "Pedido inválido."}, 400)
        where, params = montar_filtro(lista_de_textos(corpo.get("ramos")), lista_de_textos(corpo.get("secoes")), "", tribunais)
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