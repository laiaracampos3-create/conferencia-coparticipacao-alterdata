import io
import re
import unicodedata
from difflib import SequenceMatcher
import pdfplumber
import pandas as pd
import streamlit as st

st.set_page_config(
    page_title="Conferência Coparticipação x Alterdata — Turin Transportes",
    layout="wide",
)

UNIDADES_OPCOES = [
    "0002 - Ouro Branco",
    "0004 - Conselheiro Lafaiete",
    "Geral / Ambas",
]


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


def detectar_unidade_por_codigo(texto_completo: str, fallback: str) -> str:
    if re.search(r"\b0002\b", texto_completo):
        return "0002 - Ouro Branco"
    if re.search(r"\b0004\b", texto_completo):
        return "0004 - Conselheiro Lafaiete"
    return fallback


def extrair_alterdata_pdf(
    arquivo_bytes: bytes,
    nome_arquivo: str,
    unidade: str,
    verba: str,
) -> list[dict]:
    linhas = []
    texto_paginas = []

    with pdfplumber.open(io.BytesIO(arquivo_bytes)) as pdf:
        for pagina in pdf.pages:
            texto = pagina.extract_text() or ""
            texto_paginas.append(texto)
            for raw in texto.splitlines():
                linha = re.sub(r"\s*\|\s*", " ", raw).strip()
                if not linha:
                    continue
                if any(
                    k in linha
                    for k in [
                        "Relatório de Eventos Analítico",
                        "Emissão:",
                        "Página:",
                        "Evento:",
                        "Código Funcionário",
                        "Referência Qtd.",
                        "Totais:",
                        "[X]",
                    ]
                ):
                    continue
                linhas.append(linha)

    unidade_resolvida = detectar_unidade_por_codigo("\n".join(texto_paginas), unidade)
    texto_unido = " ".join(linhas)
    padrao_func = re.compile(
        r"(?:\b\d{4,6}\s+)?(?P<nome>[A-ZÀ-Ú][A-ZÀ-Ú\s]{2,}?)\s+(?P<cpf>\d{11})\s+(?P<resto>.+?)(?=(?:\s+\b\d{4,6}\s+[A-ZÀ-Ú]{2,})|$)"
    )

    registros = []
    for m in padrao_func.finditer(texto_unido):
        nome_raw = re.sub(r"\s+", " ", m.group("nome")).strip()
        if nome_raw in {"TURIN TRANSPORTES LTDA", "FUNCIONARIO", "CPF", "SALARIO"}:
            continue
        resto = m.group("resto")
        valores_encontrados = re.findall(r"-?\d+(?:[\.,]\d{2})", resto)
        if not valores_encontrados:
            continue
        valor = parse_valor_br(valores_encontrados[-1])
        chave = normalizar_nome(nome_raw, remover_conectivos=True)
        if chave:
            registros.append({
                "nome_chave": chave,
                "nome_exibicao": nome_raw,
                "cpf": m.group("cpf"),
                "unidade": unidade_resolvida,
                "verba": str(verba).strip(),
                "arquivo": nome_arquivo,
                "valor": valor,
            })
    return registros


def _limpar_nome_titular(trecho: str) -> str:
    nome = re.sub(r"^[A-Z0-9]+\s*-\s*", "", str(trecho or "").strip())
    nome = re.sub(r"\s+Tipo:.*$", "", nome, flags=re.IGNORECASE)
    nome = re.sub(r"\s+", " ", nome).strip(" -:")
    return nome


def extrair_coparticipacao_pdf(
    arquivo_bytes: bytes,
    nome_arquivo: str,
    unidade: str,
    verba: str,
) -> list[dict]:
    linhas_limpas = []
    with pdfplumber.open(io.BytesIO(arquivo_bytes)) as pdf:
        for pagina in pdf.pages:
            texto = pagina.extract_text() or ""
            for raw in texto.splitlines():
                linha = re.sub(r"\s*\|\s*", " ", raw).strip()
                if not linha:
                    continue
                if linha.startswith("Total Geral:"):
                    break
                linhas_limpas.append(linha)

    titulares = []
    titular_atual = None
    aguardando_total = False

    for i, linha in enumerate(linhas_limpas):
        nome_tit = ""

        m_tit = re.search(r"Titular\s*:?\s*(.+)$", linha, re.IGNORECASE)
        if m_tit:
            depois = m_tit.group(1).strip()
            if depois:
                nome_tit = _limpar_nome_titular(depois)
            if not nome_tit and i + 1 < len(linhas_limpas):
                nome_tit = _limpar_nome_titular(linhas_limpas[i + 1])

        if nome_tit and not re.match(
            r"^(Dt\.|Procedimento|Qtd\.|Prestador|Vl\.|Total)",
            nome_tit,
            re.IGNORECASE,
        ):
            chave = normalizar_nome(nome_tit, remover_conectivos=True)
            if chave:
                titular_atual = {
                    "nome_exibicao": nome_tit,
                    "nome_chave": chave,
                    "totais_familia": [],
                    "itens_rs": [],
                }
                titulares.append(titular_atual)
                aguardando_total = False
                continue

        if titular_atual is None:
            continue

        if re.search(r"(Total\s+Fam[íi]lia|Valor\s+Total\s+Seg\.?)", linha, re.IGNORECASE):
            vals_linha = re.findall(r"R?\$?\s*([\d\.]+,\d{2})", linha)
            if vals_linha:
                titular_atual["totais_familia"].append(parse_valor_br(vals_linha[-1]))
                aguardando_total = False
            else:
                aguardando_total = True
            continue

        if aguardando_total:
            vals_prox = re.findall(r"R?\$?\s*([\d\.]+,\d{2})", linha)
            if vals_prox:
                titular_atual["totais_familia"].append(parse_valor_br(vals_prox[-1]))
                aguardando_total = False
                continue

        if "Mensalidade:" in linha or re.match(r"^Total\s*\(", linha, re.IGNORECASE):
            continue

        valores_rs = re.findall(r"R\$\s*([\d\.]+,\d{2})", linha)
        if valores_rs:
            titular_atual["itens_rs"].append(parse_valor_br(valores_rs[-1]))

    registros = []
    for t in titulares:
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


st.title("Conferência de Coparticipação x Alterdata")
st.caption("Unidades: 0002 - Ouro Branco e 0004 - Conselheiro Lafaiete — consolidação por nome normalizado.")

similaridade_min = st.slider(
    "Limiar de similaridade para sugerir nomes semelhantes",
    min_value=0.60,
    max_value=0.98,
    value=0.82,
    step=0.02,
)

col_esq, col_dir = st.columns(2)

with col_esq:
    st.subheader("1. PDFs de Coparticipação (0002 Ouro Branco / 0004 Conselheiro Lafaiete)")
    pdfs_copart = st.file_uploader(
        "Selecione os PDFs de coparticipação das unidades",
        type=["pdf"],
        accept_multiple_files=True,
        key="upload_copart",
    )
    config_copart = []
    if pdfs_copart:
        for idx, arq in enumerate(pdfs_copart):
            c1, c2 = st.columns(2)
            padrao_idx = 0 if idx == 0 else (1 if idx == 1 else 0)
            unidade_val = c1.selectbox(
                f"Unidade ({arq.name})",
                options=UNIDADES_OPCOES,
                index=padrao_idx,
                key=f"un_cop_{idx}_{arq.name}",
            )
            verba_val = c2.text_input(
                f"Verba ({arq.name})",
                value="675",
                key=f"vb_cop_{idx}_{arq.name}",
            )
            config_copart.append({
                "arquivo": arq,
                "unidade": unidade_val,
                "verba": verba_val,
            })

with col_dir:
    st.subheader("2. PDF(s) de Verba Lançada no Alterdata")
    pdfs_alterdata = st.file_uploader(
        "Selecione um ou mais PDFs do Alterdata",
        type=["pdf"],
        accept_multiple_files=True,
        key="upload_alterdata",
    )
    config_alterdata = []
    if pdfs_alterdata:
        for idx, arq in enumerate(pdfs_alterdata):
            c1, c2 = st.columns(2)
            padrao_idx = 2 if len(pdfs_alterdata) == 1 else (0 if idx == 0 else 1)
            unidade_alt = c1.selectbox(
                f"Unidade Alterdata ({arq.name})",
                options=UNIDADES_OPCOES,
                index=padrao_idx,
                key=f"un_alt_{idx}_{arq.name}",
            )
            verba_alt = c2.text_input(
                f"Verba Alterdata ({arq.name})",
                value="675",
                key=f"vb_alt_{idx}_{arq.name}",
            )
            config_alterdata.append({
                "arquivo": arq,
                "unidade": unidade_alt,
                "verba": verba_alt,
            })

if st.button("Processar e Cruzar Relatórios", type="primary"):
    if not config_copart or not config_alterdata:
        st.error("Envie pelo menos um PDF de coparticipação e um PDF do Alterdata.")
        st.stop()

    linhas_copart = []
    for item in config_copart:
        linhas_copart.extend(
            extrair_coparticipacao_pdf(
                arquivo_bytes=item["arquivo"].getvalue(),
                nome_arquivo=item["arquivo"].name,
                unidade=item["unidade"],
                verba=item["verba"],
            )
        )

    linhas_alt = []
    for item in config_alterdata:
        linhas_alt.extend(
            extrair_alterdata_pdf(
                arquivo_bytes=item["arquivo"].getvalue(),
                nome_arquivo=item["arquivo"].name,
                unidade=item["unidade"],
                verba=item["verba"],
            )
        )

    st.info(
        f"Registros extraídos — Coparticipação: {len(linhas_copart)} | "
        f"Alterdata: {len(linhas_alt)}"
    )

    copart_df = pd.DataFrame(linhas_copart)
    alt_df = pd.DataFrame(linhas_alt)

    if copart_df.empty or alt_df.empty:
        st.warning(
            "Um dos relatórios não devolveu linhas válidas. "
            "Verifique os contadores acima."
        )
        st.stop()

    resumo_cop_un = copart_df.groupby("unidade", as_index=False).agg(
        qtd_titulares=("nome_chave", "nunique"),
        valor_cobrado=("valor", "sum"),
    )
    resumo_alt_un = alt_df.groupby("unidade", as_index=False).agg(
        qtd_funcionarios_alt=("nome_chave", "nunique"),
        valor_lancado=("valor", "sum"),
    )
    resumo_unidades = pd.merge(resumo_cop_un, resumo_alt_un, on="unidade", how="outer").fillna(0)
    resumo_unidades["diferenca"] = (
        resumo_unidades["valor_cobrado"] - resumo_unidades["valor_lancado"]
    ).round(2)

    copart_agg = copart_df.groupby("nome_chave", as_index=False).agg(
        nome_copart=("nome_exibicao", "first"),
        valor_cobrado=("valor", "sum"),
        unidade_copart=("unidade", lambda s: " | ".join(sorted(set(s)))),
        verbas_cobradas=("verba", lambda s: " | ".join(sorted(set(s)))),
        arquivos_copart=("arquivo", lambda s: " | ".join(sorted(set(s)))),
    )

    alt_agg = alt_df.groupby("nome_chave", as_index=False).agg(
        nome_alterdata=("nome_exibicao", "first"),
        cpf_alterdata=("cpf", "first"),
        valor_lancado=("valor", "sum"),
        unidade_alterdata=("unidade", lambda s: " | ".join(sorted(set(s)))),
        arquivos_alterdata=("arquivo", lambda s: " | ".join(sorted(set(s)))),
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
    base["unidade"] = base["unidade_copart"].fillna(base["unidade_alterdata"])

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
                "unidade_copart": r_cop["unidade_copart"],
                "valor_cobrado": r_cop["valor_cobrado"],
                "candidato_alterdata": melhor_nome,
                "valor_lancado_candidato": melhor_val_alt,
                "similaridade": round(melhor_score, 2),
            })

    sugestoes_df = pd.DataFrame(sugestoes)

    colunas_finais = [
        "nome_referencia",
        "cpf_alterdata",
        "unidade",
        "verbas_cobradas",
        "valor_cobrado",
        "valor_lancado",
        "diferenca",
        "status",
        "arquivos_copart",
        "arquivos_alterdata",
    ]
    resultado = base[colunas_finais].sort_values(by=["status", "unidade", "nome_referencia"])

    m1, m2, m3 = st.columns(3)
    m1.metric("Total Cobrado (R$)", f"{base['valor_cobrado'].sum():,.2f}")
    m2.metric("Total Lançado (R$)", f"{base['valor_lancado'].sum():,.2f}")
    m3.metric("Diferença Líquida (R$)", f"{base['diferenca'].sum():,.2f}")

    st.subheader("Resumo por Unidade")
    st.dataframe(resumo_unidades, use_container_width=True)

    st.subheader("Divergências e Pendências")
    st.dataframe(resultado[resultado["status"] != "Batendo"], use_container_width=True)

    st.subheader("Todos os Conferidos")
    st.dataframe(resultado, use_container_width=True)

    if not sugestoes_df.empty:
        st.subheader("Possíveis Nomes Semelhantes (Revisão)")
        st.dataframe(sugestoes_df, use_container_width=True)

    buffer_xlsx = io.BytesIO()
    with pd.ExcelWriter(buffer_xlsx, engine="openpyxl") as writer:
        resumo_unidades.to_excel(writer, sheet_name="Resumo_Unidades", index=False)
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
        file_name="conferencia_coparticipacao_0002_0004.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
