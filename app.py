import io
import re
import unicodedata
from difflib import SequenceMatcher
import pdfplumber
import pandas as pd
import streamlit as st

st.set_page_config(
    page_title="Conciliador de Todos os Eventos x Alterdata",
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


def detectar_evento_em_trecho(texto: str, nome_arquivo: str = "", fallback: str = "") -> str:
    # 1. Procura "Evento: 675" ou "Verba: 675" ou "Cód. Evento: 675"
    m = re.search(
        r"(?:C[óo]d\.?\s*)?(?:Evento|Verba)\s*[:\-]?\s*([0-9]{2,6})",
        texto,
        re.IGNORECASE,
    )
    if m:
        return m.group(1).strip()

    # 2. Tenta pegar código numérico no início do nome do arquivo (ex.: "675 - Conferencia.PDF")
    m_arq = re.match(r"^\s*([0-9]{2,6})\s*[\-_]", str(nome_arquivo or ""))
    if m_arq:
        return m_arq.group(1).strip()

    return str(fallback or "").strip()


def extrair_alterdata_pdf(
    arquivo_bytes: bytes,
    nome_arquivo: str,
    unidade: str,
    verba_fallback: str,
) -> list[dict]:
    """
    Extrai todos os eventos/funcionários de um ou mais PDFs do Alterdata,
    respeitando mudanças de "Evento: <codigo>" ao longo das páginas/linhas.
    """
    registros = []
    texto_geral = []
    evento_atual = detectar_evento_em_trecho("", nome_arquivo, verba_fallback)
    bloco_linhas = []

    def processar_bloco(linhas_bloco: list[str], ev_cod: str, un_cod: str):
        if not linhas_bloco:
            return
        texto_unido = " ".join(linhas_bloco)
        padrao_func = re.compile(
            r"(?:\b\d{4,6}\s+)?(?P<nome>[A-ZÀ-Ú][A-ZÀ-Ú\s]{2,}?)\s+(?P<cpf>\d{11})\s+(?P<resto>.+?)(?=(?:\s+\b\d{4,6}\s+[A-ZÀ-Ú]{2,})|$)"
        )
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
                    "unidade": un_cod,
                    "verba": ev_cod or "SEM_EVENTO",
                    "arquivo": nome_arquivo,
                    "valor": valor,
                })

    with pdfplumber.open(io.BytesIO(arquivo_bytes)) as pdf:
        for pagina in pdf.pages:
            texto = pagina.extract_text() or ""
            texto_geral.append(texto)
            for raw in texto.splitlines():
                linha = re.sub(r"\s*\|\s*", " ", raw).strip()
                if not linha:
                    continue

                m_ev = re.search(
                    r"(?:C[óo]d\.?\s*)?(?:Evento|Verba)\s*[:\-]?\s*([0-9]{2,6})",
                    linha,
                    re.IGNORECASE,
                )
                if m_ev:
                    novo_ev = m_ev.group(1).strip()
                    if novo_ev != evento_atual:
                        processar_bloco(bloco_linhas, evento_atual, unidade)
                        bloco_linhas = []
                        evento_atual = novo_ev
                    continue

                if any(
                    k in linha
                    for k in [
                        "Relatório de Eventos Analítico",
                        "Emissão:",
                        "Página:",
                        "Código Funcionário",
                        "Referência Qtd.",
                        "Totais:",
                        "[X]",
                    ]
                ):
                    continue
                bloco_linhas.append(linha)

    unidade_resolvida = detectar_unidade_por_codigo("\n".join(texto_geral), unidade)
    processar_bloco(bloco_linhas, evento_atual, unidade_resolvida)

    # Garante que todos os registros do arquivo recebam a unidade resolvida caso não estivesse explícita antes
    for r in registros:
        r["unidade"] = unidade_resolvida

    return registros


def _limpar_nome_titular(trecho: str) -> str:
    nome = re.sub(r"^[A-Z0-9]+\s*-\s*", "", str(trecho or "").strip())
    nome = re.sub(r"\s+Tipo:.*$", "", nome, flags=re.IGNORECASE)
    nome = re.sub(r"\s+", " ", nome).strip(" -:")
    return nome


def extrair_pdf_evento_extraido(
    arquivo_bytes: bytes,
    nome_arquivo: str,
    unidade: str,
    verba_fallback: str,
) -> list[dict]:
    """
    Extrai os valores de cada titular de um PDF extraído (ex.: demonstrativo de benefício/coparticipação),
    detectando o código do evento no próprio texto/nome do arquivo quando disponível.
    """
    linhas_limpas = []
    texto_paginas = []

    with pdfplumber.open(io.BytesIO(arquivo_bytes)) as pdf:
        for pagina in pdf.pages:
            texto = pagina.extract_text() or ""
            texto_paginas.append(texto)
            for raw in texto.splitlines():
                linha = re.sub(r"\s*\|\s*", " ", raw).strip()
                if not linha:
                    continue
                if linha.startswith("Total Geral:"):
                    break
                linhas_limpas.append(linha)

    texto_completo = "\n".join(texto_paginas)
    verba_resolvida = detectar_evento_em_trecho(texto_completo, nome_arquivo, verba_fallback)
    unidade_resolvida = detectar_unidade_por_codigo(texto_completo, unidade)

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
            "unidade": unidade_resolvida,
            "verba": verba_resolvida or "SEM_EVENTO",
            "arquivo": nome_arquivo,
            "valor": valor_final,
        })

    return registros


st.title("Conciliador Geral de Eventos — PDFs Extraídos x Alterdata")
st.caption(
    "Compara todos os eventos dos PDFs extraídos contra os eventos lançados no Alterdata | "
    "Unidades: 0002 - Ouro Branco e 0004 - Conselheiro Lafaiete."
)

similaridade_min = st.slider(
    "Limiar de similaridade para sugerir nomes semelhantes",
    min_value=0.60,
    max_value=0.98,
    value=0.82,
    step=0.02,
)

col_esq, col_dir = st.columns(2)

with col_esq:
    st.subheader("1. PDFs Extraídos dos Eventos (todas as verbas e unidades)")
    pdfs_extraidos = st.file_uploader(
        "Selecione um ou mais PDFs extraídos dos eventos",
        type=["pdf"],
        accept_multiple_files=True,
        key="upload_extraidos",
    )
    config_extraidos = []
    if pdfs_extraidos:
        for idx, arq in enumerate(pdfs_extraidos):
            c1, c2 = st.columns(2)
            padrao_un = 0 if idx % 2 == 0 else 1
            unidade_val = c1.selectbox(
                f"Unidade ({arq.name})",
                options=UNIDADES_OPCOES,
                index=padrao_un,
                key=f"un_ext_{idx}_{arq.name}",
            )
            verba_sugerida = detectar_evento_em_trecho("", arq.name, "675")
            verba_val = c2.text_input(
                f"Evento/Verba ({arq.name})",
                value=verba_sugerida,
                key=f"vb_ext_{idx}_{arq.name}",
            )
            config_extraidos.append({
                "arquivo": arq,
                "unidade": unidade_val,
                "verba": verba_val,
            })

with col_dir:
    st.subheader("2. PDFs de Eventos Lançados no Alterdata")
    pdfs_alterdata = st.file_uploader(
        "Selecione um ou mais PDFs de eventos do Alterdata",
        type=["pdf"],
        accept_multiple_files=True,
        key="upload_alterdata",
    )
    config_alterdata = []
    if pdfs_alterdata:
        for idx, arq in enumerate(pdfs_alterdata):
            c1, c2 = st.columns(2)
            unidade_alt = c1.selectbox(
                f"Unidade Alterdata ({arq.name})",
                options=UNIDADES_OPCOES,
                index=2,
                key=f"un_alt_{idx}_{arq.name}",
            )
            verba_sugerida_alt = detectar_evento_em_trecho("", arq.name, "675")
            verba_alt = c2.text_input(
                f"Evento fallback ({arq.name})",
                value=verba_sugerida_alt,
                key=f"vb_alt_{idx}_{arq.name}",
            )
            config_alterdata.append({
                "arquivo": arq,
                "unidade": unidade_alt,
                "verba": verba_alt,
            })

if st.button("Comparar Todos os Eventos", type="primary"):
    if not config_extraidos or not config_alterdata:
        st.error("Envie pelo menos um PDF extraído e um PDF do Alterdata.")
        st.stop()

    linhas_ext = []
    for item in config_extraidos:
        linhas_ext.extend(
            extrair_pdf_evento_extraido(
                arquivo_bytes=item["arquivo"].getvalue(),
                nome_arquivo=item["arquivo"].name,
                unidade=item["unidade"],
                verba_fallback=item["verba"],
            )
        )

    linhas_alt = []
    for item in config_alterdata:
        linhas_alt.extend(
            extrair_alterdata_pdf(
                arquivo_bytes=item["arquivo"].getvalue(),
                nome_arquivo=item["arquivo"].name,
                unidade=item["unidade"],
                verba_fallback=item["verba"],
            )
        )

    st.info(
        f"Registros extraídos — PDFs Extraídos: {len(linhas_ext)} | "
        f"Alterdata: {len(linhas_alt)}"
    )

    ext_df = pd.DataFrame(linhas_ext)
    alt_df = pd.DataFrame(linhas_alt)

    if ext_df.empty or alt_df.empty:
        st.warning(
            "Um dos lados não devolveu linhas válidas. "
            "Verifique os contadores acima."
        )
        st.stop()

    # Cruzamento por Evento (verba) + Nome normalizado
    ext_agg = ext_df.groupby(["verba", "nome_chave"], as_index=False).agg(
        nome_pdf=("nome_exibicao", "first"),
        valor_pdf=("valor", "sum"),
        unidade_pdf=("unidade", lambda s: " | ".join(sorted(set(s)))),
        arquivos_pdf=("arquivo", lambda s: " | ".join(sorted(set(s)))),
    )

    alt_agg = alt_df.groupby(["verba", "nome_chave"], as_index=False).agg(
        nome_alterdata=("nome_exibicao", "first"),
        cpf_alterdata=("cpf", "first"),
        valor_alterdata=("valor", "sum"),
        unidade_alterdata=("unidade", lambda s: " | ".join(sorted(set(s)))),
        arquivos_alterdata=("arquivo", lambda s: " | ".join(sorted(set(s)))),
    )

    base = pd.merge(ext_agg, alt_agg, on=["verba", "nome_chave"], how="outer")
    base["valor_pdf"] = base["valor_pdf"].fillna(0.0).round(2)
    base["valor_alterdata"] = base["valor_alterdata"].fillna(0.0).round(2)
    base["diferenca"] = (base["valor_pdf"] - base["valor_alterdata"]).round(2)

    def classificar_status(row) -> str:
        if row["valor_pdf"] > 0 and row["valor_alterdata"] == 0:
            return "No PDF extraído e não lançado no Alterdata"
        if row["valor_alterdata"] > 0 and row["valor_pdf"] == 0:
            return "Lançado no Alterdata e não consta no PDF extraído"
        if abs(row["diferenca"]) > 0.01:
            return "Divergência de valor"
        return "Batendo"

    base["status"] = base.apply(classificar_status, axis=1)
    base["nome_referencia"] = base["nome_pdf"].fillna(base["nome_alterdata"])
    base["unidade"] = base["unidade_pdf"].fillna(base["unidade_alterdata"])

    # Resumo consolidado por Evento/Verba
    resumo_eventos = base.groupby("verba", as_index=False).agg(
        qtd_linhas=("nome_chave", "count"),
        qtd_batendo=("status", lambda s: int((s == "Batendo").sum())),
        qtd_divergencias=("status", lambda s: int((s != "Batendo").sum())),
        total_pdf_extraido=("valor_pdf", "sum"),
        total_alterdata=("valor_alterdata", "sum"),
        diferenca_total=("diferenca", "sum"),
    )
    for col in ["total_pdf_extraido", "total_alterdata", "diferenca_total"]:
        resumo_eventos[col] = resumo_eventos[col].round(2)

    # Resumo por Unidade (0002 - Ouro Branco / 0004 - Conselheiro Lafaiete)
    resumo_ext_un = ext_df.groupby("unidade", as_index=False).agg(
        qtd_registros_pdf=("nome_chave", "count"),
        valor_pdf_extraido=("valor", "sum"),
    )
    resumo_alt_un = alt_df.groupby("unidade", as_index=False).agg(
        qtd_registros_alt=("nome_chave", "count"),
        valor_alterdata=("valor", "sum"),
    )
    resumo_unidades = pd.merge(resumo_ext_un, resumo_alt_un, on="unidade", how="outer").fillna(0)
    resumo_unidades["diferenca"] = (
        resumo_unidades["valor_pdf_extraido"] - resumo_unidades["valor_alterdata"]
    ).round(2)

    # Sugestões de nomes semelhantes dentro do mesmo evento
    apenas_pdf = base[base["status"] == "No PDF extraído e não lançado no Alterdata"]
    apenas_alt = base[base["status"] == "Lançado no Alterdata e não consta no PDF extraído"]

    sugestoes = []
    for _, r_pdf in apenas_pdf.iterrows():
        cand_evento = apenas_alt[apenas_alt["verba"] == r_pdf["verba"]]
        pool = cand_evento if not cand_evento.empty else apenas_alt
        melhor_nome = ""
        melhor_score = 0.0
        melhor_val_alt = 0.0
        melhor_ev_alt = ""
        for _, r_alt in pool.iterrows():
            score = SequenceMatcher(None, r_pdf["nome_chave"], r_alt["nome_chave"]).ratio()
            if score > melhor_score:
                melhor_score = score
                melhor_nome = r_alt["nome_alterdata"]
                melhor_val_alt = r_alt["valor_alterdata"]
                melhor_ev_alt = r_alt["verba"]
        if melhor_score >= similaridade_min:
            sugestoes.append({
                "evento_pdf": r_pdf["verba"],
                "nome_pdf": r_pdf["nome_pdf"],
                "unidade_pdf": r_pdf["unidade_pdf"],
                "valor_pdf": r_pdf["valor_pdf"],
                "evento_alterdata": melhor_ev_alt,
                "candidato_alterdata": melhor_nome,
                "valor_alterdata": melhor_val_alt,
                "similaridade": round(melhor_score, 2),
            })

    sugestoes_df = pd.DataFrame(sugestoes)

    colunas_finais = [
        "verba",
        "nome_referencia",
        "cpf_alterdata",
        "unidade",
        "valor_pdf",
        "valor_alterdata",
        "diferenca",
        "status",
        "arquivos_pdf",
        "arquivos_alterdata",
    ]
    resultado = base[colunas_finais].sort_values(
        by=["status", "verba", "unidade", "nome_referencia"]
    )

    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Total PDFs Extraídos (R$)", f"{base['valor_pdf'].sum():,.2f}")
    m2.metric("Total Alterdata (R$)", f"{base['valor_alterdata'].sum():,.2f}")
    m3.metric("Diferença Geral (R$)", f"{base['diferenca'].sum():,.2f}")
    m4.metric("Total Divergências", int((resultado["status"] != "Batendo").sum()))

    st.subheader("Resumo por Evento / Verba")
    st.dataframe(resumo_eventos, use_container_width=True)

    st.subheader("Resumo por Unidade")
    st.dataframe(resumo_unidades, use_container_width=True)

    eventos_disponiveis = ["Todos"] + sorted(resultado["verba"].dropna().unique().tolist())
    evento_selecionado = st.selectbox("Filtrar por evento/verba:", options=eventos_disponiveis)

    df_visao = (
        resultado if evento_selecionado == "Todos" else resultado[resultado["verba"] == evento_selecionado]
    )

    st.subheader("Divergências por Evento")
    st.dataframe(df_visao[df_visao["status"] != "Batendo"], use_container_width=True)

    st.subheader("Todos os Lançamentos por Evento")
    st.dataframe(df_visao, use_container_width=True)

    if not sugestoes_df.empty:
        st.subheader("Possíveis Nomes Semelhantes (Revisão)")
        st.dataframe(sugestoes_df, use_container_width=True)

    buffer_xlsx = io.BytesIO()
    with pd.ExcelWriter(buffer_xlsx, engine="openpyxl") as writer:
        resumo_eventos.to_excel(writer, sheet_name="Resumo_Eventos", index=False)
        resumo_unidades.to_excel(writer, sheet_name="Resumo_Unidades", index=False)
        resultado[resultado["status"] != "Batendo"].to_excel(
            writer, sheet_name="Divergencias_Eventos", index=False
        )
        resultado[resultado["status"] == "Batendo"].to_excel(
            writer, sheet_name="Batendo_Eventos", index=False
        )
        ext_df.to_excel(writer, sheet_name="Detalhe_PDFs_Extraidos", index=False)
        alt_df.to_excel(writer, sheet_name="Detalhe_Alterdata", index=False)
        if not sugestoes_df.empty:
            sugestoes_df.to_excel(
                writer, sheet_name="Possiveis_Nomes_Parecidos", index=False
            )
    buffer_xlsx.seek(0)

    st.download_button(
        label="Baixar Relatório Geral de Eventos (.xlsx)",
        data=buffer_xlsx,
        file_name="conferencia_geral_eventos_alterdata.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
