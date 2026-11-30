import io
import re
import unicodedata
from difflib import SequenceMatcher
import pdfplumber
import pandas as pd

st_import_ok = True
try:
    import streamlit as st
except ImportError:
    st_import_ok = False

if st_import_ok:
    st.set_page_config(
        page_title="Conferência Coparticipação x Alterdata",
        layout="wide",
    )


def normalizar_nome(nome: str, remover_conectivos: bool = True) -> str:
    texto = str(nome or "").upper().strip()
    texto = unicodedata.normalize("NFKD", texto)
    texto = "".join(ch for ch in texto if not unicodedata.combining(ch))
    texto = re.sub(r"[^A-Z\s]", " ", texto)
    partes = [p for p in texto.split() if p]
    if remover_conectivos:
        conectivos = {"DE", "DA", "DO", "DOS", "DAS", "E"}
        partes = [p for p in partes if p not in conectivos]
    return " ".join(partes)


def parse_valor_br(valor_str: str) -> float:
    limpo = re.sub(r"[^\d,\.-]", "", str(valor_str or "")).strip()
    if not limpo:
        return 0.0
    negativo = limpo.startswith("-")
    limpo = limpo.lstrip("-")
    if "," in limpo:
        limpo = limpo.replace(".", "").replace(",", ".")
    elif limpo.count(".") == 1:
        # Trata casos como "71.11" ou "75.48" em que o ponto atua como decimal
        parte_int, parte_dec = limpo.split(".")
        if len(parte_dec) == 2:
            limpo = f"{parte_int.replace('.', '')}.{parte_dec}"
        else:
            limpo = limpo.replace(".", "")
    else:
        limpo = limpo.replace(".", "")
    try:
        val = float(limpo)
    except ValueError:
        val = 0.0
    return -val if negativo else val


def extrair_alterdata_pdf(arquivo_bytes: bytes, nome_arquivo: str, verba: str) -> list[dict]:
    """
    Extrai registos do Relatório de Eventos Analítico do Alterdata.
    No layout do Alterdata, cada funcionário tem código (6 dígitos), nome e CPF (11 dígitos),
    sendo o último valor numérico do bloco o 'Valor do Evento'.
    """
    linhas = []
    with pdfplumber.open(io.BytesIO(arquivo_bytes)) as pdf:
        for pagina in pdf.pages:
            texto = pagina.extract_text() or ""
            for raw in texto.splitlines():
                linha = raw.strip()
                if not linha or linha == "|":
                    continue
                if any(
                    k in linha
                    for k in [
                        "Relatório de Eventos Analítico",
                        "Emissão:",
                        "Página:",
                        "Evento:",
                        "Código",
                        "Funcionário",
                        "Totais:",
                        "[X]",
                    ]
                ):
                    continue
                linhas.append(linha)

    # Junta o texto para localizar blocos por CPF (11 dígitos) precedido pelo nome
    # Padrão típico: <NOME EM MAIÚSCULAS> <CPF 11 DÍGITOS> ... <VALORES>
    texto_unido = " ".join(linhas)
    # Remove separadores "|" soltos
    texto_unido = re.sub(r"\s*\|\s*", " ", texto_unido)

    padrao_func = re.compile(
        r"(?:\b\d{6}\s+)?(?P<nome>[A-ZÀ-Ú][A-ZÀ-Ú\s]{2,}?)\s+(?P<cpf>\d{11})\s+(?P<resto>.+?)(?=(?:\s+\d{6}\s+[A-ZÀ-Ú])|(?:\s+Totais:)|$)"
    )

    registros = []
    for m in padrao_func.finditer(texto_unido):
        nome_raw = re.sub(r"\s+", " ", m.group("nome")).strip()
        resto = m.group("resto")
        # Procura números decimais (ex.: 309,76 ou 71.11); o último costuma ser o Valor do Evento
        valores_encontrados = re.findall(r"-?\d+(?:[\.,]\d{2})", resto)
        if not valores_encontrados:
            continue
        valor = parse_valor_br(valores_encontrados[-1])
        chave = normalizar_nome(nome_raw, remover_conectivos=True)
        if chave:
            registros.append({
                "nome_chave": chave,
                "nome_exibicao": nome_raw,
                "unidade": "Alterdata",
                "verba": str(verba).strip(),
                "arquivo": nome_arquivo,
                "valor": valor,
            })
    return registros


def extrair_coparticipacao_pdf(
    arquivo_bytes: bytes,
    nome_arquivo: str,
    unidade: str,
    verba: str,
) -> list[dict]:
    """
    Extrai valores por Titular no demonstrativo OPS / coparticipação.
    Prioriza 'Total Família' ou 'Valor Total Seg.' do titular; se não existir no bloco,
    soma os valores em R$ associados ao titular.
    """
    titulares = []
    titular_atual = None

    with pdfplumber.open(io.BytesIO(arquivo_bytes)) as pdf:
        for pagina in pdf.pages:
            texto = pagina.extract_text() or ""
            for raw in texto.splitlines():
                linha = raw.strip()
                if not linha or linha == "|":
                    continue
                if linha.startswith("Total Geral:"):
                    break

                # Deteta linha de Titular, ex.: "Titular: U10239151362200EE - ADILSON HENRIQUES GONCALVES"
                m_tit = re.search(
                    r"Titular:\s*[A-Z0-9]+\s*-\s*([A-ZÀ-Ú\s\.\-]+?)(?:\s+Tipo:|\s*$)",
                    linha,
                )
                if m_tit:
                    nome_tit = re.sub(r"\s+", " ", m_tit.group(1)).strip()
                    titular_atual = {
                        "nome_exibicao": nome_tit,
                        "nome_chave": normalizar_nome(nome_tit, remover_conectivos=True),
                        "totais_familia": [],
                        "itens_rs": [],
                    }
                    titulares.append(titular_atual)
                    continue

                if titular_atual is None:
                    continue

                # Captura Total Família / Valor Total Seg.
                m_tot = re.search(
                    r"(?:Total\s+Família|Valor\s+Total\s+Seg\.?)\s*:?\s*R?\$?\s*([\d\.]+,\d{2})",
                    linha,
                    re.IGNORECASE,
                )
                if m_tot:
                    titular_atual["totais_familia"].append(parse_valor_br(m_tot.group(1)))
                    continue

                # Ignora linhas de mensalidade ou totais gerais de página
                if "Mensalidade:" in linha or linha.startswith("Total("):
                    continue

                # Captura valores R$ de procedimentos caso não haja Total Família
                valores_rs = re.findall(r"R\$\s*([\d\.]+,\d{2})", linha)
                if valores_rs:
                    titular_atual["itens_rs"].append(parse_valor_br(valores_rs[-1]))

    registros = []
    for t in titulares:
        if not t["nome_chave"]:
            continue
        if t["totais_familia"]:
            valor_final = round(sum(t["totais_familia"]), 2)
        elif t["itens_rs"]:
            valor_final = round(sum(t["itens_rs"]), 2)
        else:
            valor_final = 0.0

        registros.append({
            "nome_chave": t["nome_chave"],
            "nome_exibicao": t["nome_exibicao"],
            "unidade": unidade,
            "verba": str(verba).strip(),
            "arquivo": nome_arquivo,
            "valor": valor_final,
        })

    return registros


if st_import_ok:
    st.title("Conferência de Coparticipação x Alterdata")
    st.caption("Consolidação de múltiplos PDFs por nome normalizado e exportação em Excel (.xlsx).")

    similaridade_min = st.slider(
        "Limiar de similaridade para sugerir nomes semelhantes",
        min_value=0.60,
        max_value=0.98,
        value=0.80,
        step=0.02,
    )

    col_esq, col_dir = st.columns(2)

    with col_esq:
        st.subheader("1. PDFs de Coparticipação (por unidade/plano)")
        pdfs_copart = st.file_uploader(
            "Selecione um ou mais PDFs de coparticipação",
            type=["pdf"],
            accept_multiple_files=True,
            key="upload_copart",
        )
        config_arquivos = []
        if pdfs_copart:
            for idx, arq in enumerate(pdfs_copart):
                c1, c2 = st.columns(2)
                unidade_val = c1.text_input(
                    f"Unidade ({arq.name})",
                    value=f"Unidade {idx + 1}",
                    key=f"un_{idx}_{arq.name}",
                )
                verba_val = c2.text_input(
                    f"Verba ({arq.name})",
                    value="675",
                    key=f"vb_{idx}_{arq.name}",
                )
                config_arquivos.append({
                    "arquivo": arq,
                    "unidade": unidade_val,
                    "verba": verba_val,
                })

    with col_dir:
        st.subheader("2. PDF de Verba Lançada no Alterdata")
        pdf_alterdata = st.file_uploader(
            "Selecione o PDF do Alterdata",
            type=["pdf"],
            accept_multiple_files=False,
            key="upload_alterdata",
        )
        verba_alt = st.text_input("Código da verba no Alterdata", value="675")

    if st.button("Processar e Cruzar Relatórios", type="primary"):
        if not config_arquivos or not pdf_alterdata:
            st.error("Envie pelo menos um PDF de coparticipação e o PDF do Alterdata.")
            st.stop()

        linhas_copart = []
        for item in config_arquivos:
            linhas_copart.extend(
                extrair_coparticipacao_pdf(
                    arquivo_bytes=item["arquivo"].getvalue(),
                    nome_arquivo=item["arquivo"].name,
                    unidade=item["unidade"],
                    verba=item["verba"],
                )
            )

        linhas_alt = extrair_alterdata_pdf(
            arquivo_bytes=pdf_alterdata.getvalue(),
            nome_arquivo=pdf_alterdata.name,
            verba=verba_alt,
        )

        copart_df = pd.DataFrame(linhas_copart)
        alt_df = pd.DataFrame(linhas_alt)

        if copart_df.empty or alt_df.empty:
            st.warning(
                "Não foram extraídas linhas válidas de um ou ambos os PDFs. "
                "Verifique se os ficheiros têm texto selecionável."
            )
            st.stop()

        copart_agg = copart_df.groupby("nome_chave", as_index=False).agg(
            nome_copart=("nome_exibicao", "first"),
            valor_cobrado=("valor", "sum"),
            unidades=("unidade", lambda s: " | ".join(sorted(set(s)))),
            verbas_cobradas=("verba", lambda s: " | ".join(sorted(set(s)))),
            arquivos_origem=("arquivo", lambda s: " | ".join(sorted(set(s)))),
        )

        alt_agg = alt_df.groupby("nome_chave", as_index=False).agg(
            nome_alterdata=("nome_exibicao", "first"),
            valor_lancado=("valor", "sum"),
        )

        base = pd.merge(copart_agg, alt_agg, on="nome_chave", how="outer")
        base["valor_cobrado"] = base["valor_cobrado"].fillna(0.0).round(2)
        base["valor_lancado"] = base["valor_lancado"].fillna(0.0).round(2)
        base["diferenca"] = (base["valor_cobrado"] - base["valor_lancado"]).round(2)

        def classificar_status(row) -> str:
            if row["valor_cobrado"] > 0 and row["valor_lancado"] == 0:
                return "Cobrado e não lançado no Alterdata"
            if row["valor_lancado"] > 0 and row["valor_cobrado"] == 0:
                return "Lançado no Alterdata e não cobrado"
            if abs(row["diferenca"]) > 0.01:
                return "Divergência de valor"
            return "Batendo"

        base["status"] = base.apply(classificar_status, axis=1)
        base["nome_referencia"] = base["nome_copart"].fillna(base["nome_alterdata"])

        apenas_copart = base[base["status"] == "Cobrado e não lançado no Alterdata"]
        apenas_alt = base[base["status"] == "Lançado no Alterdata e não cobrado"]

        sugestoes = []
        for _, r_cop in apenas_copart.iterrows():
            melhor_nome = ""
            melhor_score = 0.0
            melhor_val_alt = 0.0
            for _, r_alt in apenas_alt.iterrows():
                score = SequenceMatcher(None, r_cop["nome_chave"], r_alt["nome_chave"]).ratio()
                if score > melhor_score:
                    melhor_score = score
                    melhor_nome = r_alt["nome_alterdata"]
                    melhor_val_alt = r_alt["valor_lancado"]
            if melhor_score >= similaridade_min:
                sugestoes.append({
                    "nome_copart": r_cop["nome_copart"],
                    "valor_cobrado": r_cop["valor_cobrado"],
                    "unidades": r_cop["unidades"],
                    "candidato_alterdata": melhor_nome,
                    "valor_lancado_candidato": melhor_val_alt,
                    "similaridade": round(melhor_score, 2),
                })

        sugestoes_df = pd.DataFrame(sugestoes)

        colunas_finais = [
            "nome_referencia",
            "unidades",
            "verbas_cobradas",
            "valor_cobrado",
            "valor_lancado",
            "diferenca",
            "status",
            "arquivos_origem",
        ]
        resultado = base[colunas_finais].sort_values(by=["status", "nome_referencia"])

        m1, m2, m3 = st.columns(3)
        m1.metric("Total Cobrado (R$)", f"{base['valor_cobrado'].sum():,.2f}")
        m2.metric("Total Lançado (R$)", f"{base['valor_lancado'].sum():,.2f}")
        m3.metric("Diferença Líquida (R$)", f"{base['diferenca'].sum():,.2f}")

        st.subheader("Divergências e Pendências")
        st.dataframe(resultado[resultado["status"] != "Batendo"], use_container_width=True)

        st.subheader("Todos os Conferidos")
        st.dataframe(resultado, use_container_width=True)

        if not sugestoes_df.empty:
            st.subheader("Possíveis Nomes Semelhantes (Revisão)")
            st.dataframe(sugestoes_df, use_container_width=True)

        buffer_xlsx = io.BytesIO()
        with pd.ExcelWriter(buffer_xlsx, engine="openpyxl") as writer:
            resultado[resultado["status"] != "Batendo"].to_excel(
                writer, sheet_name="Divergencias", index=False
            )
            resultado[resultado["status"] == "Batendo"].to_excel(
                writer, sheet_name="Batendo", index=False
            )
            copart_df.to_excel(writer, sheet_name="Detalhe_PDFs", index=False)
            alt_df.to_excel(writer, sheet_name="Detalhe_Alterdata", index=False)
            if not sugestoes_df.empty:
                sugestoes_df.to_excel(
                    writer, sheet_name="Possiveis_Nomes_Parecidos", index=False
                )
        buffer_xlsx.seek(0)

        st.download_button(
            label="Baixar Relatório Consolidado (.xlsx)",
            data=buffer_xlsx,
            file_name="conferencia_coparticipacao_alterdata.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
