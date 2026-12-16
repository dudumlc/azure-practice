"""
Atualização dos Informativos do STF pela planilha oficial (parte do botão "Verificar agora").

Não conhece HTTP de entrada nem Azure Functions: roda e é testado sozinho (como atualizar.py, do STJ).

Passos:
  1. Pergunta ao STF se a planilha mudou (cabeçalhos ETag / Last-Modified / Content-Length guardados no `meta-stf`).
     Se não mudou, termina em menos de 1 segundo.
  2. Baixa a planilha (~10 MB) e lê só as linhas das edições >= a última que já está na base.
  3. CRIA os julgados que faltam (nunca regrava um existente, para não apagar o vetor dele) e atualiza o `meta-stf`
     a cada edição, então se o tempo acabar a próxima verificação continua de onde parou.

Limite de tempo: com `orcamento_s`, para com estado "parcial" (o botão libera na hora, é só apertar de novo).

Devolve o mesmo formato de atualizar.py: estado ("ok" | "sem_novidade" | "parcial" | "bloqueio" | "erro"),
edicoes_novas, julgados_novos, a_revisar, mensagem; mais `particoes` (edições que receberam julgados, para vetorizar).
"""
import io
import time

from cosmos_util import agora, tentar
from registro_julgado import META_PARTICAO
from registro_stf import META_ID_STF, montar_docs, numero_da_edicao, texto

URL_PLANILHA = "http://www.stf.jus.br/arquivo/cms/informativoSTF/anexo/Informativo_Dados/Dados_InformativosSTF.xlsx"
USER_AGENT = "buscador-jurisprudencia/0.1 (uso pessoal)"
TAMANHO_PEDACO = 64 * 1024
RESERVA_LEITURA_S = 4          # depois de baixar, ainda precisa de alguns segundos para ler a planilha


class STFRecusou(Exception):
    """O site do STF recusou ou não respondeu (403, 429, 5xx)."""


class PrazoEsgotado(Exception):
    """Acabou o tempo desta chamada."""


def assinatura_da_planilha(cabecalhos):
    """ETag, data de modificação e tamanho juntos: se algum mudar, a planilha mudou. None = o STF não informou nada."""
    baixos = {str(k).lower(): v for k, v in dict(cabecalhos or {}).items()}
    partes = [str(baixos[c]) for c in ("etag", "last-modified", "content-length") if baixos.get(c)]
    return "|".join(partes) or None


def ler_linhas(conteudo):
    """Bytes do .xlsx -> lista de dicionários (cabeçalho da linha 1 como chave), primeira aba."""
    from openpyxl import load_workbook
    wb = load_workbook(io.BytesIO(conteudo), read_only=True, data_only=True)
    try:
        linhas = wb.worksheets[0].iter_rows(values_only=True)
        cabecalho = [str(c).strip() if c is not None else "" for c in next(linhas)]
        return [dict(zip(cabecalho, valores)) for valores in linhas if any(v is not None for v in valores)]
    finally:
        wb.close()


def ler_meta(container):
    try:
        return tentar(container.read_item, META_ID_STF, partition_key=META_PARTICAO)
    except Exception as erro:
        if "NotFound" in type(erro).__name__:
            return None
        raise


def problemas_dos_docs(docs):
    """Motivos para uma pessoa olhar a edição (a planilha às vezes vem sem ramo, sem data ou sem título)."""
    saida = []
    for rotulo, falta in (("sem ramo informado", lambda d: not d["ramos"]), ("sem data de julgamento", lambda d: not d["data_julgamento"]),
                          ("sem título", lambda d: not d["tema"])):
        n = sum(1 for d in docs if falta(d))
        if n:
            saida.append(f"{n} julgado(s) {rotulo}")
    return saida


def _conferir_assinatura(sessao, url, timeout):
    """HEAD no arquivo. Devolve a assinatura (ou None se o STF não respondeu de forma útil); recusa vira STFRecusou."""
    try:
        r = sessao.head(url, timeout=timeout, allow_redirects=True)
    except Exception:
        return None                                   # o download logo depois mostra o erro de verdade
    if r.status_code in (403, 429) or r.status_code >= 500:
        raise STFRecusou(f"HTTP {r.status_code}")
    return assinatura_da_planilha(r.headers) if r.status_code == 200 else None


def _baixar(sessao, url, prazo, relogio):
    """-> (bytes, assinatura). Para com PrazoEsgotado se o tempo (menos a reserva de leitura) acabar."""
    r = sessao.get(url, stream=True, timeout=(10, 20))
    try:
        if r.status_code in (403, 429) or r.status_code >= 500:
            raise STFRecusou(f"HTTP {r.status_code}")
        if r.status_code != 200:
            raise RuntimeError(f"o STF respondeu HTTP {r.status_code} ao baixar a planilha")
        conteudo = bytearray()
        for pedaco in r.iter_content(TAMANHO_PEDACO):
            conteudo += pedaco
            if prazo is not None and relogio() > prazo - RESERVA_LEITURA_S:
                raise PrazoEsgotado("download")
        return bytes(conteudo), assinatura_da_planilha(r.headers)
    finally:
        if hasattr(r, "close"):
            r.close()


def _gravar_edicao(container, edicao, docs):
    """Cria só o que falta nesta edição. Devolve (criados, edicao_ja_existia)."""
    ja = set(tentar(lambda: list(container.query_items(
        "SELECT VALUE c.id FROM c WHERE c.edicao = @e", parameters=[{"name": "@e", "value": edicao}], partition_key=edicao))))
    criados = 0
    for d in docs:
        if d["id"] in ja:
            continue
        try:
            tentar(container.create_item, d)
        except Exception as erro:
            if type(erro).__name__ == "CosmosResourceExistsError":
                continue
            raise
        criados += 1
    return criados, bool(ja)


def atualizar_stf(container, sessao=None, progresso=None, orcamento_s=None, relogio=time.monotonic,
                  ler=ler_linhas, url=URL_PLANILHA):
    progresso = progresso or (lambda texto_: None)
    resultado = {"estado": "sem_novidade", "edicoes_novas": [], "julgados_novos": 0, "a_revisar": {},
                 "particoes": [], "mensagem": ""}
    inicio = relogio()
    prazo = None if orcamento_s is None else inicio + orcamento_s

    meta = ler_meta(container)
    if not meta or not meta.get("ultima_edicao"):
        resultado.update(estado="erro", mensagem="A base ainda não tem o documento 'meta-stf': rode ingestao/importar_informativos_stf.py.")
        return resultado
    ultima = int(meta["ultima_edicao"])

    if sessao is None:
        import requests
        sessao = requests.Session()
        sessao.headers["User-Agent"] = USER_AGENT

    parou_por_tempo = False
    try:
        progresso("STF: conferindo se a planilha mudou…")
        assinatura = _conferir_assinatura(sessao, url, 10)
        if assinatura and assinatura == meta.get("planilha_assinatura"):
            meta["ultima_verificacao"] = agora()
            tentar(container.upsert_item, meta)
            resultado["mensagem"] = "Nenhuma edição nova no STF."
            return resultado

        progresso("STF: baixando a planilha…")
        conteudo, assinatura_get = _baixar(sessao, url, prazo, relogio)
        assinatura = assinatura_get or assinatura
        progresso("STF: lendo a planilha…")
        linhas = [l for l in ler(conteudo) if texto(l.get("Informativo")).isdigit() and int(texto(l["Informativo"])) >= ultima]
        docs, _ignoradas = montar_docs(linhas)
        por_edicao = {}
        for d in docs:
            por_edicao.setdefault(d["edicao"], []).append(d)

        for edicao in sorted(por_edicao):                         # da mais antiga para a mais nova: o meta só avança
            if prazo is not None and relogio() > prazo:
                parou_por_tempo = True
                break
            numero = numero_da_edicao(edicao)
            progresso(f"STF: gravando a edição {numero}…")
            criados, ja_existia = _gravar_edicao(container, edicao, por_edicao[edicao])
            if not criados:
                continue
            resultado["julgados_novos"] += criados
            resultado["particoes"].append(edicao)
            meta["ultima_edicao"] = max(int(meta["ultima_edicao"]), numero)
            meta["total_julgados"] = (meta.get("total_julgados") or 0) + criados
            meta["atualizado_em"] = agora()
            if not ja_existia:
                resultado["edicoes_novas"].append(f"STF {numero}")
                meta["total_edicoes"] = (meta.get("total_edicoes") or 0) + 1
            problemas = problemas_dos_docs(por_edicao[edicao])
            if problemas:
                resultado["a_revisar"][f"STF {numero}"] = problemas
            meta["ultima_verificacao"] = agora()
            tentar(container.upsert_item, meta)

        if not parou_por_tempo:
            meta["ultima_verificacao"] = agora()
            if assinatura:
                meta["planilha_assinatura"] = assinatura          # só depois de ler tudo: se parou antes, confere de novo
            tentar(container.upsert_item, meta)
    except STFRecusou as erro:
        resultado.update(estado="bloqueio", mensagem=f"O site do STF recusou o pedido ({erro}). Tente de novo mais tarde.")
        return resultado
    except PrazoEsgotado:
        parou_por_tempo = True
    except Exception as erro:
        resultado.update(estado="erro", mensagem=f"Falha ao atualizar o STF: {type(erro).__name__}: {erro}")
        return resultado

    novos = resultado["julgados_novos"]
    if parou_por_tempo:
        resultado["estado"] = "parcial"
        resultado["mensagem"] = ("A planilha do STF demorou e o tempo desta chamada acabou"
                                 + (f" (gravei {novos} julgados)" if novos else "") + ". Aperte o botão de novo.")
    elif novos:
        resultado["estado"] = "ok"
        n = len(resultado["edicoes_novas"])
        if n:
            resultado["mensagem"] = f"STF: {n} edição(ões) nova(s) ({', '.join(e[4:] for e in resultado['edicoes_novas'])}); {novos} julgados."
        else:
            resultado["mensagem"] = f"STF: {novos} julgado(s) novo(s) em edição que já estava na base."
    else:
        resultado["mensagem"] = "Nenhuma edição nova no STF."
    return resultado
