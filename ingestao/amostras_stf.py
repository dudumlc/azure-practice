"""
Baixa amostras do Informativo STF para eu escrever o extrator, e confere até que edição antiga o endereço funciona.
Não grava nada no Cosmos e faz poucos pedidos (com pausa). Gera os arquivos na pasta outputs/amostras_stf/.

Uso (raiz do projeto, com o .venv ativo):
    python ingestao/amostras_stf.py
Depois envie para mim o texto que aparecer no terminal e os arquivos da pasta outputs/amostras_stf/.
"""
import os
import time

import requests

USER_AGENT = "buscador-jurisprudencia/0.1 (uso pessoal)"
HTML = "https://www.stf.jus.br/arquivo/informativo/documento/informativo{n}.htm"
PDF = "https://www.stf.jus.br/arquivo/cms/informativoSTF/anexo/Informativo_PDF/Informativo_stf_{n}.pdf"
PLANILHA = "https://www.stf.jus.br/arquivo/cms/informativoSTF/anexo/Informativo_Dados/Dados_InformativosSTF.xlsx"
SALVAR_HTML = [1233, 1100, 1000]            # amostras completas (uma recente, uma do meio e uma mais antiga)
SONDAR = [1, 100, 300, 500, 700, 800, 900, 950, 1000, 1001, 1100, 1233, 1234, 1235, 1240, 1250]
PASTA = os.path.join("outputs", "amostras_stf")
PAUSA = 1.5


def pegar(sessao, url):
    try:
        return sessao.get(url, timeout=60)
    except requests.RequestException as erro:
        print(f"  falhou: {erro}")
        return None


def main():
    os.makedirs(PASTA, exist_ok=True)
    s = requests.Session()
    s.headers["User-Agent"] = USER_AGENT

    print("Endereço em HTML: status e tamanho por edição")
    for n in SONDAR:
        r = pegar(s, HTML.format(n=n))
        print(f"  {n}: {'sem resposta' if r is None else f'{r.status_code}, {len(r.content):,} bytes'}")
        if r is not None and r.status_code == 200 and n in SALVAR_HTML:
            with open(os.path.join(PASTA, f"informativo{n}.htm"), "wb") as f:
                f.write(r.content)
        time.sleep(PAUSA)

    print("Endereço em PDF (só confere se existe)")
    for n in (1233, 1000):
        r = pegar(s, PDF.format(n=n))
        print(f"  {n}: {'sem resposta' if r is None else f'{r.status_code}, {len(r.content):,} bytes'}")
        time.sleep(PAUSA)

    print("Planilha de dados dos informativos")
    r = pegar(s, PLANILHA)
    if r is not None and r.status_code == 200:
        with open(os.path.join(PASTA, "Dados_InformativosSTF.xlsx"), "wb") as f:
            f.write(r.content)
        print(f"  baixada: {len(r.content):,} bytes")
    else:
        print(f"  não baixou: {'sem resposta' if r is None else r.status_code}")
    print(f"\nArquivos em {PASTA}. Envie-os junto com este texto.")


if __name__ == "__main__":
    main()
