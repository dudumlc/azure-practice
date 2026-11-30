"""
Filtros em cascata (tribunal, ramo do direito, seção/órgão julgador).

Sem Azure: recebe um índice leve da base (uma tupla por julgado) e devolve, para cada filtro, as opções e a
quantidade de julgados, considerando o que está marcado nos OUTROS filtros (o filtro em si não restringe as
próprias opções, para dar para marcar mais de um valor). Ex.: com "Direito Penal" marcado, as seções mostram só
as que têm julgados de Direito Penal; as opções de ramo continuam todas, com as contagens dentro das seções marcadas.
"""
from collections import Counter

TIPO_STF = "informativo-stf"


def tribunal_de(tipo):
    """Tudo o que não é do STF é do STJ (inclui documentos antigos sem `tipo`)."""
    return "stf" if tipo == TIPO_STF else "stj"


def registro(doc):
    """Documento do Cosmos -> (tribunal, ramos, seção)."""
    return (tribunal_de(doc.get("tipo")), tuple(doc.get("ramos") or ()), doc.get("secao") or "")


def calcular(indice, tribunais=(), ramos=(), secoes=()):
    """-> {"tribunais": [...], "ramos": [...], "secoes": [...]}, cada item {"valor", "total"}; só valores com total > 0."""
    tribunais, ramos, secoes = set(tribunais), set(ramos), set(secoes)

    def passa(reg, ignorar):
        t, rs, s = reg
        if ignorar != "tribunal" and tribunais and t not in tribunais:
            return False
        if ignorar != "ramo" and ramos and not ramos.intersection(rs):
            return False
        if ignorar != "secao" and secoes and s not in secoes:
            return False
        return True

    c_trib, c_ramo, c_secao = Counter(), Counter(), Counter()
    for reg in indice:
        if passa(reg, "tribunal"):
            c_trib[reg[0]] += 1
        if passa(reg, "ramo"):
            c_ramo.update(set(reg[1]))
        if passa(reg, "secao") and reg[2]:
            c_secao[reg[2]] += 1

    def itens(contagem):
        return [{"valor": v, "total": n} for v, n in sorted(contagem.items())]
    return {"tribunais": itens(c_trib), "ramos": itens(c_ramo), "secoes": itens(c_secao)}
