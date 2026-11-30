"""
Monta os documentos do Cosmos DB a partir da planilha oficial dos Informativos do STF
(Dados_InformativosSTF.xlsx, uma linha por julgado).

Sem dependência de Azure, pandas ou openpyxl: recebe linhas já lidas (dicionários cujas chaves são os
cabeçalhos da planilha), como registro_julgado.py faz para o STJ. Assim a mesma lógica serve à carga local
e, mais adiante, à atualização semanal.

Mesmo formato de documento do STJ (id, edicao, tipo, processo_principal, processo, secao, ramos, tema,
destaque, inteiro_teor, tema_busca, destaque_busca, link, obs, resumo_ia), mais campos próprios do STF.
"""
import hashlib
import re
from datetime import date, datetime, timezone

from registro_julgado import META_PARTICAO, normalizar

TIPO_INFORMATIVO_STF = "informativo-stf"
PREFIXO_EDICAO = "informativo-stf-"            # evita choque com o STJ (ambos têm edição "0911", por exemplo)
META_ID_STF = "meta-stf"                       # controle da "última edição" do STF, separado do `meta` do STJ
URL_EDICAO = "https://www.stf.jus.br/arquivo/informativo/documento/informativo{numero}.htm"
FONTE = "STF - Informativo (portal.stf.jus.br)"
TRECHO_MAX = 600
PARTICULAS = {"de", "da", "do", "dos", "das", "e"}


def edicao_do_numero(numero):
    """1238 -> 'informativo-stf-1238'; com 4 dígitos para a ordem alfabética coincidir com a numérica."""
    return f"{PREFIXO_EDICAO}{int(numero):04d}"


def numero_da_edicao(edicao):
    return int(edicao[len(PREFIXO_EDICAO):])


def texto(valor):
    """Célula -> texto sem espaços sobrando; vazio vira ''."""
    if valor is None:
        return ""
    return str(valor).strip()


def nome_proprio(nome):
    """'MIN. CÁRMEN LÚCIA' -> 'Min. Cármen Lúcia'; 'MIN. LUIZ FUX' -> 'Min. Luiz Fux'."""
    palavras = []
    for i, p in enumerate(texto(nome).lower().split()):
        palavras.append(p if (p in PARTICULAS and i > 0) else p[:1].upper() + p[1:])
    return " ".join(palavras)


def numero_com_pontos(numero):
    n = texto(numero)
    return f"{int(n):,}".replace(",", ".") if n.isdigit() else n


def data_iso(valor):
    """datetime/date/'2026-11-10 03:00:00' -> '2026-11-10'; inválida -> None."""
    if isinstance(valor, (datetime, date)):
        return valor.strftime("%Y-%m-%d")
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})", texto(valor))
    if not m:
        return None
    try:
        date(int(m[1]), int(m[2]), int(m[3]))
    except ValueError:
        return None
    return m[0]


def data_br(iso):
    return f"{iso[8:10]}/{iso[5:7]}/{iso[:4]}" if iso else ""


def lista(valor, separador=";"):
    itens = []
    for x in texto(valor).split(separador):
        x = x.strip()
        if x and x not in itens:
            itens.append(x)
    return itens


def trecho_inicial(corpo, limite=TRECHO_MAX):
    """Começo do texto, cortado em fim de frase (ou de palavra) — para julgados antigos sem resumo."""
    corpo = re.sub(r"\s+", " ", texto(corpo))
    if len(corpo) <= limite:
        return corpo
    corte = corpo.rfind(". ", 0, limite)
    if corte >= limite // 2:
        return corpo[:corte + 1]
    return corpo[:limite].rsplit(" ", 1)[0] + "…"


def identificar_processo(linha):
    """'ADI 4.188/RJ', 'HC 193.726 AgR-AgR/DF'."""
    p = f"{texto(linha.get('Classe Processo'))} {numero_com_pontos(linha.get('Número Processo'))}".strip()
    if texto(linha.get("Incidente Julgamento")):
        p += f" {texto(linha['Incidente Julgamento'])}"
    if texto(linha.get("UF")):
        p += f"/{texto(linha['UF'])}"
    return p


def descrever_processo(principal, linha, iso):
    """Parecido com o `processo` do STJ: 'ADI 4.188/RJ, Rel. Min. Nunes Marques, Plenário (Virtual), julgado em 10/11/2026.'"""
    partes = [principal]
    if texto(linha.get("Relator")):
        partes.append(f"Rel. {nome_proprio(linha['Relator'])}")
    if texto(linha.get("Redator Acórdão")):
        partes.append(f"red. do acórdão {nome_proprio(linha['Redator Acórdão'])}")
    orgao = texto(linha.get("Órgão Julgador"))
    if orgao:
        partes.append(orgao + (" (Virtual)" if texto(linha.get("Tipo Julgamento")) == "Virtual" else ""))
    if iso:
        partes.append(f"julgado em {data_br(iso)}")
    return ", ".join(partes) + "."


def montar_destaque(linha):
    """(texto, de onde veio). Resumo e/ou tese fixada; sem nenhum dos dois (edições antigas), o começo da notícia."""
    resumo, tese = texto(linha.get("Resumo")), texto(linha.get("Tese Julgado"))
    if resumo and tese:
        return f"{resumo}\n\nTese fixada: {tese}", "resumo+tese"
    if resumo:
        return resumo, "resumo"
    if tese:
        return f"Tese fixada: {tese}", "tese"
    return trecho_inicial(linha.get("Notícia completa") or linha.get("Notícia")), "noticia"


def montar_docs(linhas):
    """Linhas da planilha -> (documentos, linhas_ignoradas). Ids estáveis: edição + processo + nº de ocorrência."""
    ocorrencias, docs, ignoradas = {}, [], 0
    for linha in linhas:
        numero = texto(linha.get("Informativo"))
        tema = texto(linha.get("Título"))
        teor = texto(linha.get("Notícia completa")) or texto(linha.get("Notícia"))
        if not numero.isdigit() or not (tema or teor):
            ignoradas += 1
            continue
        edicao = edicao_do_numero(numero)
        principal = identificar_processo(linha)
        n = ocorrencias.get((edicao, principal), 0) + 1
        ocorrencias[(edicao, principal)] = n
        iso = data_iso(linha.get("Data Julgamento"))
        destaque, fonte_destaque = montar_destaque(linha)
        tema_rg = texto(linha.get("Tema RG"))
        doc = {
            "id": hashlib.sha1(f"{edicao}|{principal}|{n}".encode()).hexdigest()[:16],
            "edicao": edicao,
            "tipo": TIPO_INFORMATIVO_STF,
            "processo_principal": principal,
            "processo": descrever_processo(principal, linha, iso),
            "secao": texto(linha.get("Órgão Julgador")).upper(),      # maiúsculas como no STJ ("PRIMEIRA TURMA"): um filtro só para os dois
            "ramos": [r.upper() for r in lista(linha.get("Ramo Direito"))],
            "tema": tema,
            "destaque": destaque,
            "destaque_fonte": fonte_destaque,
            "inteiro_teor": teor,
            "tema_busca": normalizar(tema),
            "destaque_busca": normalizar(destaque),
            "link": URL_EDICAO.format(numero=int(numero)),
            "obs": [texto(linha["Observação"])] if texto(linha.get("Observação")) else [],
            "resumo_ia": None,
            "relator": nome_proprio(linha.get("Relator")),
            "redator": nome_proprio(linha.get("Redator Acórdão")) or None,
            "data_julgamento": iso,
            "materia": lista(linha.get("Matéria")),
            "legislacao": texto(linha.get("Legislação")) or None,
            "repercussao_geral": texto(linha.get("Repercussão Geral")) == "Sim",
            "tema_rg": int(tema_rg) if tema_rg.isdigit() else None,
        }
        docs.append(doc)
    return docs, ignoradas


def montar_meta_stf(docs):
    """Documento de controle do STF (equivale ao `meta` do STJ, com a própria última edição)."""
    agora = datetime.now(timezone.utc).isoformat(timespec="seconds")
    edicoes = {d["edicao"] for d in docs}
    return {
        "id": META_ID_STF,
        "edicao": META_PARTICAO,
        "tipo": "meta-stf",
        "ultima_edicao": max(numero_da_edicao(e) for e in edicoes) if edicoes else None,
        "total_edicoes": len(edicoes),
        "total_julgados": len(docs),
        "atualizado_em": agora,
        "ultima_verificacao": agora,
        "fonte": FONTE,
    }
