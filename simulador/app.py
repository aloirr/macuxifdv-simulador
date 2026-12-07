"""Tela do Macuxi FDV · Simulador do banco do cliente (Tkinter, sem dependência além do Python).

Abas:
- Empresa: dados da empresa simulada, seletor API REST (/v1) vs. Legado (/v1/entrada) e chave no keyring (8 chars).
- Dados: cadastros locais + recebidos do ERP (Pedidos, Pré-cadastros, Notas fiscais somente leitura, Títulos) e ações unitárias REST.
- Integração: quadro de permissões da chave, caixa amigável de HTTP 403, envio em lote e recebimento mão dupla.
- Endpoints: catálogo completo e executor dos endpoints ativos da API REST v1 do Macuxi ERP (JSON, XML, PDF DANFE e bateria completa).
- Histórico: lotes REST/legado, operações unitárias (POST/PATCH/PUT/DELETE), recebimentos (GET), simulações de endpoints, filtro por data, exportar TXT, erros por linha e trava 30%.
"""
from __future__ import annotations

import json
import os
import queue
import threading
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

from . import config
from . import contrato as k
from . import endpoints as ep
from .api import (
    ClienteApi,
    ErroAmigavel,
    ErroModoApi,
    ErroRede,
    OperadorUnitario,
    ResultadoSimulacaoEndpoint,
    SimuladorEndpoints,
    Sincronizador,
    SincronizadorRecebimento,
    VERSAO_SIMULADOR,
    explicar,
)
from .banco import Banco, formatar_historico_txt, parsear_data_filtro
from .bapcentral import SincronizadorBapCentral, extrair_bap_central, garantir_repo_bap_central, gravar_pacote_vm

AZUL = "#0B3B5C"
VERDE = "#166534"
VERMELHO = "#B91C1C"
AMBAR = "#92400E"
CINZA_TXT = "#555555"

ROTULO_OPERACAO = {
    "lote": "Lote REST",
    "lote_completo": "Lote completo",
    "lote_legado": "Lote legado",
    "unitario_post": "Unitário POST",
    "unitario_patch": "Unitário PATCH",
    "unitario_put": "Unitário PUT",
    "unitario_delete": "Unitário DELETE",
    "recebimento_get": "Recebimento GET",
    "simulacao_get": "Simulação GET",
    "simulacao_post": "Simulação POST",
    "simulacao_patch": "Simulação PATCH",
    "simulacao_put": "Simulação PUT",
    "simulacao_delete": "Simulação DELETE",
}

FILTRO_OPERACAO = {
    "Todas (Lote, Unitário, Recebimento e Simulação)": "todas",
    "Lote": "lote",
    "Unitário": "unitario",
    "Recebimento": "recebimento",
    "Simulação endpoint": "simulacao",
}


class App(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title(f"Macuxi FDV · Simulador do banco do cliente {VERSAO_SIMULADOR}")
        self.geometry("1200x720")
        self.minsize(980, 600)
        self.empresa = config.carregar()
        self.banco = Banco(config.pasta_dados() / "banco_cliente.sqlite3")
        self.fila: queue.Queue[object] = queue.Queue()
        self.sinc: Sincronizador | None = None
        self.sinc_receb: SincronizadorRecebimento | None = None
        self.sinc_bap: SincronizadorBapCentral | None = None
        self.sim_ep: SimuladorEndpoints | None = None
        self.rodando = False
        self.automatico = False
        self._historico_atual: list[dict] = []
        self._endpoints_filtrados: list[ep.EspecificacaoEndpoint] = []
        self._resultados_endpoints: dict[str, ResultadoSimulacaoEndpoint] = {}
        self._endpoint_atual: ep.EspecificacaoEndpoint | None = None
        self._estilo()
        self.abas = ttk.Notebook(self)
        self.abas.pack(fill="both", expand=True, padx=8, pady=8)
        self.aba_empresa = ttk.Frame(self.abas, padding=12)
        self.aba_dados = ttk.Frame(self.abas, padding=8)
        self.aba_integ = ttk.Frame(self.abas, padding=12)
        self.aba_endpoints = ttk.Frame(self.abas, padding=8)
        self.aba_hist = ttk.Frame(self.abas, padding=8)
        self.abas.add(self.aba_empresa, text="Empresa")
        self.abas.add(self.aba_dados, text="Dados")
        self.abas.add(self.aba_integ, text="Integração")
        self.abas.add(self.aba_endpoints, text=f"Endpoints ({len(ep.CATALOGO_ENDPOINTS_REST)})")
        self.abas.add(self.aba_hist, text="Histórico")
        self._montar_empresa()
        self._montar_dados()
        self._montar_integracao()
        self._montar_endpoints()
        self._montar_historico()
        self._atualizar_cabecalhos_modo()
        self.after(300, self._ler_fila)
        if all(self.banco.contar(c) == 0 for c in k.ORDEM) and self.empresa.pasta_csv.exists():
            self.after(500, self._importar_pasta)
        if self.empresa.pasta_bap_central and not os.environ.get("PYTEST_CURRENT_TEST"):
            self.after(700, self._atualizar_repo_bap_ao_abrir)

    def _estilo(self) -> None:
        s = ttk.Style(self)
        try:
            s.theme_use("vista")
        except tk.TclError:
            s.theme_use("clam")
        s.configure("Titulo.TLabel", font=("Segoe UI", 13, "bold"), foreground=AZUL)
        s.configure("Subtitulo.TLabel", font=("Segoe UI", 10, "bold"), foreground=AZUL)
        s.configure("Badge.TLabel", font=("Segoe UI", 9, "bold"), foreground=AZUL)
        s.configure("Erro403Titulo.TLabel", font=("Segoe UI", 10, "bold"), foreground=VERMELHO)
        s.configure("OkTitulo.TLabel", font=("Segoe UI", 10, "bold"), foreground=VERDE)
        s.configure("Treeview", rowheight=22)

    # ------------------------------------------------------------------------------------------------------- Empresa
    def _montar_empresa(self) -> None:
        f = self.aba_empresa
        topo = ttk.Frame(f)
        topo.pack(fill="x", pady=(0, 8))
        ttk.Label(topo, text="Configuração da empresa simulada e da integração com o Macuxi ERP", style="Titulo.TLabel").pack(side="left")
        self.lbl_contrato_badge = ttk.Label(topo, text="", style="Badge.TLabel")
        self.lbl_contrato_badge.pack(side="right")

        colunas = ttk.Frame(f)
        colunas.pack(fill="both", expand=True)
        colunas.columnconfigure(0, weight=1, uniform="emp")
        colunas.columnconfigure(1, weight=1, uniform="emp")
        colunas.rowconfigure(0, weight=1)

        esq = ttk.LabelFrame(colunas, text="Empresa simulada (o cliente do ERP)", padding=10)
        esq.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        esq.columnconfigure(1, weight=1)

        dir_ = ttk.LabelFrame(colunas, text="Integração com o Macuxi ERP", padding=10)
        dir_.grid(row=0, column=1, sticky="nsew", padx=(8, 0))
        dir_.columnconfigure(1, weight=1)

        self.vars: dict[str, tk.StringVar] = {}
        campos_emp = [
            ("razao_social", "Razão social"),
            ("nome_fantasia", "Nome fantasia"),
            ("cnpj", "CNPJ"),
            ("codigo_empresa_erp", "Código da empresa no ERP"),
            ("cidade", "Cidade"),
            ("uf", "UF"),
        ]
        for linha, (nome, rot) in enumerate(campos_emp):
            self._campo(esq, linha, nome, rot)

        info_db = ttk.LabelFrame(esq, text="Banco local (SQLite)", padding=8)
        info_db.grid(row=len(campos_emp) + 1, column=0, columnspan=2, sticky="ew", pady=(16, 0))
        ttk.Label(
            info_db,
            text=f"{self.banco.caminho}\n{len(k.ORDEM)} cadastros locais (mockup-data) + {len(k.RECURSOS_RETORNO_ERP)} tabelas de retorno do ERP "
                 "(pedidos_erp, pre_cadastros_erp, notas_fiscais_erp, titulos_erp).",
            foreground=CINZA_TXT,
            justify="left",
            wraplength=500,
        ).pack(anchor="w")

        self._campo(dir_, 0, "erp_url", "Endereço do ERP")
        self._campo(dir_, 1, "conector_id", "Código do conector")

        ttk.Label(dir_, text="Modo da API").grid(row=2, column=0, sticky="nw", pady=4, padx=(0, 12))
        quadro_modo = ttk.Frame(dir_)
        quadro_modo.grid(row=2, column=1, sticky="ew", pady=4)
        self.var_modo_api = tk.StringVar(value=self.empresa.modo_api)
        ttk.Radiobutton(
            quadro_modo,
            text="API REST (/v1) — padrão (Lotes + Unitário + Mão dupla)",
            value=config.MODO_REST_V1,
            variable=self.var_modo_api,
            command=self._atualizar_cabecalhos_modo,
        ).pack(anchor="w")
        ttk.Radiobutton(
            quadro_modo,
            text="Legado (/v1/entrada — transição · somente lotes)",
            value=config.MODO_ENTRADA_LEGADO,
            variable=self.var_modo_api,
            command=self._atualizar_cabecalhos_modo,
        ).pack(anchor="w")

        self._campo(dir_, 3, "intervalo_min", "Envio automático a cada (min)")
        self._campo(dir_, 4, "pasta_mockup", "Pasta dos CSV (vazio = mockup-data)")
        self._campo(dir_, 5, "pasta_bap_central", "Pasta BAP Central (atualização 1 clique)")
        self._campo(dir_, 6, "repo_bap_central", "Repositório Git BAP Central (clone/pull)")

        ttk.Label(dir_, text="Nova chave da API").grid(row=7, column=0, sticky="w", pady=4, padx=(0, 12))
        self.var_chave = tk.StringVar()
        ttk.Entry(dir_, textvariable=self.var_chave, show="•").grid(row=7, column=1, sticky="ew", pady=4)

        ttk.Label(dir_, text="Chave guardada").grid(row=8, column=0, sticky="w", pady=4, padx=(0, 12))
        self.lbl_chave = ttk.Label(
            dir_,
            text=self._texto_chave_guardada(),
            foreground=AZUL,
            font=("Consolas", 9, "bold"),
        )
        self.lbl_chave.grid(row=8, column=1, sticky="w", pady=4)

        self.lbl_cabecalhos_info = ttk.Label(
            dir_,
            text="",
            foreground=CINZA_TXT,
            wraplength=500,
            justify="left",
        )
        self.lbl_cabecalhos_info.grid(row=9, column=0, columnspan=2, sticky="ew", pady=(10, 0))

        faixa_seg = ttk.Frame(f)
        faixa_seg.pack(fill="x", pady=(8, 6))
        ttk.Label(
            faixa_seg,
            text="Segurança (Regra 1): a chave fica somente no Gerenciador de Credenciais do Windows (keyring), "
                 "nunca em empresa.json, log ou erro. A tela exibe só os 8 primeiros caracteres.",
            foreground=CINZA_TXT,
        ).pack(side="left")

        # Barra única no rodapé (ação principal à esquerda, destrutiva à direita)
        rodape = ttk.Frame(f)
        rodape.pack(fill="x", pady=(4, 0))
        ttk.Button(rodape, text="Salvar configurações", command=self._salvar_empresa).pack(side="left")
        ttk.Button(rodape, text="Escolher pasta dos CSV…", command=self._escolher_pasta).pack(side="left", padx=6)
        ttk.Button(rodape, text="Escolher pasta BAP Central…", command=self._escolher_pasta_bap_central).pack(side="left", padx=6)
        ttk.Button(rodape, text="Limpar chave do cofre", command=self._limpar_chave).pack(side="right")

    def _texto_chave_guardada(self) -> str:
        return config.prefixo(config.ler_chave(self.empresa.conector_id))

    def _campo(self, f, linha: int, nome: str, rotulo: str) -> None:
        ttk.Label(f, text=rotulo).grid(row=linha, column=0, sticky="w", pady=4, padx=(0, 12))
        v = tk.StringVar(value=str(getattr(self.empresa, nome)))
        self.vars[nome] = v
        ttk.Entry(f, textvariable=v).grid(row=linha, column=1, sticky="ew", pady=4)

    def _atualizar_cabecalhos_modo(self) -> None:
        modo = self.var_modo_api.get() if hasattr(self, "var_modo_api") else self.empresa.modo_api
        rot_modo = "API REST (/v1)" if modo == config.MODO_REST_V1 else "Legado (/v1/entrada)"
        conector = self.vars["conector_id"].get().strip() if hasattr(self, "vars") and "conector_id" in self.vars else self.empresa.conector_id
        pref = config.prefixo(config.ler_chave(conector or self.empresa.conector_id))

        if hasattr(self, "lbl_contrato_badge"):
            self.lbl_contrato_badge.config(text=f"Contrato oficial: ADR 0027 · Modo {rot_modo}")
        if hasattr(self, "lbl_cabecalhos_info"):
            self.lbl_cabecalhos_info.config(
                text=f"Cabeçalhos enviados: Authorization: Bearer <chave> · X-Macuxi-Conector-Id: {conector or self.empresa.conector_id} · Idempotency-Key (escritas e lotes)."
            )
        if hasattr(self, "lbl_modo_badge"):
            self.lbl_modo_badge.config(text=f"Modo: {rot_modo}")
        if hasattr(self, "lbl_conector_badge"):
            self.lbl_conector_badge.config(text=f"Conector: {conector or self.empresa.conector_id}")
        if hasattr(self, "lbl_chave_badge"):
            self.lbl_chave_badge.config(text=f"Chave: {pref}")
        if hasattr(self, "lbl_auto_info"):
            estado_auto = "ligado" if self.automatico else "desligado"
            self.lbl_auto_info.config(text=f"Envio automático: {estado_auto} (intervalo: {self.empresa.intervalo_min} min)")

    def _salvar_empresa(self) -> None:
        for nome, v in self.vars.items():
            valor = v.get().strip()
            setattr(self.empresa, nome, int(valor or 15) if nome == "intervalo_min" else valor)
        self.empresa.modo_api = self.var_modo_api.get() or config.MODO_REST_V1
        if not k.cnpj_valido(self.empresa.cnpj):
            messagebox.showwarning("CNPJ", "O CNPJ da empresa simulada está com dígito inválido (só aviso; a empresa foi salva).")
        config.salvar(self.empresa)
        if self.var_chave.get().strip():
            no_cofre = config.gravar_chave(self.empresa.conector_id, self.var_chave.get().strip())
            self.var_chave.set("")
            if not no_cofre:
                messagebox.showinfo("Chave", "O cofre do Windows não respondeu: a chave vale só até fechar o programa.")
        self.lbl_chave.config(text=self._texto_chave_guardada())
        self._atualizar_cabecalhos_modo()
        self._atualizar_estado_botoes_dados()
        self._log(f"Empresa salva (modo {self.empresa.modo_api}).")

    def _limpar_chave(self) -> None:
        if messagebox.askyesno("Limpar chave", f"Remover a chave guardada para o conector '{self.empresa.conector_id}'?"):
            config.remover_chave(self.empresa.conector_id)
            self.var_chave.set("")
            self.lbl_chave.config(text=self._texto_chave_guardada())
            self._atualizar_cabecalhos_modo()
            self._log("Chave removida do cofre.")

    def _escolher_pasta(self) -> None:
        p = filedialog.askdirectory(title="Pasta com os CSV (mockup-data)")
        if p:
            self.vars["pasta_mockup"].set(p)

    def _escolher_pasta_bap_central(self) -> None:
        p = filedialog.askdirectory(title="Pasta da BAP Central (com RELATORIOS/DADOS)")
        if p:
            self.vars["pasta_bap_central"].set(p)

    # ------------------------------------------------------------------------------------------------------- Dados
    def _rotulo_combo_cad(self, cad: str) -> str:
        return f"{k.ROTULOS[cad]} (/v1/{k.RECURSO_REST[cad]})"

    def _montar_dados(self) -> None:
        f = self.aba_dados
        # Topo exclusivo para navegação de grupo, tabela e busca (sem botões de ação no topo)
        barra_grupo = ttk.Frame(f)
        barra_grupo.pack(fill="x", pady=(0, 4))
        ttk.Label(barra_grupo, text="Grupo:").pack(side="left", padx=(0, 6))
        self.var_grupo = tk.StringVar(value="locais")
        self.rb_locais = ttk.Radiobutton(
            barra_grupo, text=f"Cadastros locais ({len(k.ORDEM)})", value="locais", variable=self.var_grupo,
            command=self._ao_trocar_grupo,
        )
        self.rb_locais.pack(side="left", padx=(0, 8))
        ttk.Separator(barra_grupo, orient="vertical").pack(side="left", fill="y", padx=6, pady=2)
        ttk.Label(barra_grupo, text="Recebidos do ERP:", foreground=AZUL).pack(side="left", padx=(0, 6))
        self.rb_pedidos = ttk.Radiobutton(
            barra_grupo, text="Pedidos (0)", value="pedidos_erp", variable=self.var_grupo,
            command=self._ao_trocar_grupo,
        )
        self.rb_pedidos.pack(side="left", padx=4)
        self.rb_precad = ttk.Radiobutton(
            barra_grupo, text="Pré-cadastros (0)", value="pre_cadastros_erp", variable=self.var_grupo,
            command=self._ao_trocar_grupo,
        )
        self.rb_precad.pack(side="left", padx=4)
        self.rb_notas = ttk.Radiobutton(
            barra_grupo, text="Notas fiscais (0)", value="notas_fiscais_erp", variable=self.var_grupo,
            command=self._ao_trocar_grupo,
        )
        self.rb_notas.pack(side="left", padx=4)
        self.rb_titulos = ttk.Radiobutton(
            barra_grupo, text="Títulos (0)", value="titulos_erp", variable=self.var_grupo,
            command=self._ao_trocar_grupo,
        )
        self.rb_titulos.pack(side="left", padx=4)
        ttk.Label(barra_grupo, text="Duplo clique abre edição/detalhe", foreground=CINZA_TXT).pack(side="right")

        topo = ttk.Frame(f)
        topo.pack(fill="x", pady=(0, 6))
        ttk.Label(topo, text="Tabela:").pack(side="left")
        self.var_cad = tk.StringVar(value=self._rotulo_combo_cad(k.ORDEM[0]))
        self.cb_cad = ttk.Combobox(
            topo,
            textvariable=self.var_cad,
            values=[self._rotulo_combo_cad(c) for c in k.ORDEM],
            state="readonly",
            width=36,
        )
        self.cb_cad.pack(side="left", padx=6)
        self.cb_cad.bind("<<ComboboxSelected>>", lambda _e: self._listar())
        self.lbl_total = ttk.Label(topo, text="", foreground=VERDE)
        self.lbl_total.pack(side="left", padx=(8, 0))

        self.var_busca = tk.StringVar()
        e = ttk.Entry(topo, textvariable=self.var_busca, width=32)
        e.pack(side="right")
        e.bind("<Return>", lambda _e: self._listar())
        ttk.Label(topo, text="Buscar:").pack(side="right", padx=(12, 6))

        quadro = ttk.Frame(f)
        quadro.pack(fill="both", expand=True)
        self.grade = ttk.Treeview(quadro, show="headings", selectmode="browse")
        sy = ttk.Scrollbar(quadro, orient="vertical", command=self.grade.yview)
        sx = ttk.Scrollbar(quadro, orient="horizontal", command=self.grade.xview)
        self.grade.configure(yscrollcommand=sy.set, xscrollcommand=sx.set)
        self.grade.grid(row=0, column=0, sticky="nsew")
        sy.grid(row=0, column=1, sticky="ns")
        sx.grid(row=1, column=0, sticky="ew")
        quadro.rowconfigure(0, weight=1)
        quadro.columnconfigure(0, weight=1)
        self.grade.bind("<Double-1>", lambda _e: self._editar())
        self.grade.bind("<<TreeviewSelect>>", lambda _e: self._atualizar_contexto_dados())

        # Faixa contextual acima do rodapé
        ctx = ttk.Frame(f)
        ctx.pack(fill="x", pady=(6, 4))
        self.lbl_contexto = ttk.Label(ctx, text="", foreground=AZUL)
        self.lbl_contexto.pack(side="left")

        # Barra única no rodapé (ações à esquerda, destrutivas à direita)
        rodape = ttk.Frame(f)
        rodape.pack(fill="x", pady=(2, 0))
        self.bt_novo = ttk.Button(rodape, text="Novo (POST)", command=self._novo)
        self.bt_novo.pack(side="left")
        self.bt_editar = ttk.Button(rodape, text="Editar (PATCH)", command=self._editar)
        self.bt_editar.pack(side="left", padx=4)
        self.bt_enviar_unitario = ttk.Button(rodape, text="Enviar só este registro (PUT)", command=self._enviar_unitario)
        self.bt_enviar_unitario.pack(side="left", padx=4)
        self.bt_conferir = ttk.Button(rodape, text="Conferir", command=self._conferir)
        self.bt_conferir.pack(side="left", padx=4)
        self.bt_importar = ttk.Button(rodape, text="Importar pasta CSV", command=self._importar_pasta)
        self.bt_importar.pack(side="left", padx=4)
        self.bt_exportar = ttk.Button(rodape, text="Exportar CSV", command=self._exportar)
        self.bt_exportar.pack(side="left", padx=4)
        self.bt_abrir_ep = ttk.Button(rodape, text="Simular endpoints", command=self._abrir_na_aba_endpoints)
        self.bt_abrir_ep.pack(side="left", padx=4)

        self.bt_excluir = ttk.Button(rodape, text="Excluir local", command=self._excluir)
        self.bt_excluir.pack(side="right", padx=(4, 0))
        self.bt_inativar = ttk.Button(rodape, text="Inativar (DELETE)", command=self._inativar)
        self.bt_inativar.pack(side="right")

        self._atualizar_contadores_recebidos()
        self._atualizar_estado_botoes_dados()
        self._listar()

    def _selecionar_grupo(self, grupo: str) -> None:
        self.var_grupo.set(grupo)
        self._ao_trocar_grupo()

    def _ao_trocar_grupo(self) -> None:
        self._atualizar_estado_botoes_dados()
        self._listar()

    def _atualizar_contadores_recebidos(self) -> None:
        if not hasattr(self, "rb_pedidos"):
            return
        n_ped = self.banco.contar_recebidos("pedidos_erp")
        n_pre = self.banco.contar_recebidos("pre_cadastros_erp")
        n_nf = self.banco.contar_recebidos("notas_fiscais_erp")
        n_tit = self.banco.contar_recebidos("titulos_erp")
        self.rb_pedidos.config(text=f"Pedidos ({n_ped})")
        self.rb_precad.config(text=f"Pré-cadastros ({n_pre})")
        self.rb_notas.config(text=f"Notas fiscais ({n_nf})")
        self.rb_titulos.config(text=f"Títulos ({n_tit})")

    def _atualizar_estado_botoes_dados(self) -> None:
        if not hasattr(self, "bt_novo"):
            return
        grupo = self.var_grupo.get()
        eh_local = grupo == "locais"
        eh_notas = grupo == "notas_fiscais_erp"
        eh_pedidos = grupo == "pedidos_erp"
        eh_titulos = grupo == "titulos_erp"
        self.cb_cad.state(["!disabled"] if eh_local else ["disabled"])

        if eh_local:
            for bt in (self.bt_novo, self.bt_editar, self.bt_enviar_unitario, self.bt_conferir,
                       self.bt_importar, self.bt_exportar, self.bt_inativar, self.bt_excluir, self.bt_abrir_ep):
                bt.state(["!disabled"])
            self.bt_editar.config(text="Editar (PATCH)")
            self.bt_inativar.config(text="Inativar (DELETE)")
            self.bt_abrir_ep.config(text="Simular endpoints")
        elif eh_notas:
            # RN-INF-19: Notas fiscais são estritamente somente leitura
            for bt in (self.bt_novo, self.bt_editar, self.bt_enviar_unitario, self.bt_conferir,
                       self.bt_importar, self.bt_exportar, self.bt_inativar, self.bt_excluir):
                bt.state(["disabled"])
            self.bt_abrir_ep.state(["!disabled"])
            self.bt_abrir_ep.config(text="Consultar XML / DANFE / Eventos")
        else:
            for bt in (self.bt_novo, self.bt_enviar_unitario, self.bt_conferir,
                       self.bt_importar, self.bt_exportar, self.bt_excluir):
                bt.state(["disabled"])
            self.bt_editar.state(["!disabled"])
            self.bt_editar.config(text="Ver detalhe")
            self.bt_abrir_ep.state(["!disabled"])
            if eh_pedidos:
                self.bt_inativar.state(["!disabled"])
                self.bt_inativar.config(text="Cancelar pedido")
                self.bt_abrir_ep.config(text="Endpoints de Pedidos")
            elif eh_titulos:
                self.bt_inativar.state(["!disabled"])
                self.bt_inativar.config(text="Cancelar título (DELETE)")
                self.bt_abrir_ep.config(text="Endpoints de Títulos / Baixas")
            else:
                self.bt_inativar.state(["disabled"])
                self.bt_inativar.config(text="Inativar (DELETE)")
                self.bt_abrir_ep.config(text="Endpoints de Pré-cadastros")

    def _cad(self) -> str:
        val = self.var_cad.get()
        for c in k.ORDEM:
            if val == k.ROTULOS[c] or val == self._rotulo_combo_cad(c) or val.startswith(k.ROTULOS[c] + " ("):
                return c
        return k.ORDEM[0]

    def _listar(self) -> None:
        grupo = self.var_grupo.get() if hasattr(self, "var_grupo") else "locais"
        self._atualizar_contadores_recebidos()
        self.grade.delete(*self.grade.get_children())

        if grupo == "locais":
            cad = self._cad()
            cols = k.colunas(cad)
            self.grade["columns"] = cols
            for c in cols:
                self.grade.heading(c, text=c)
                self.grade.column(c, width=150 if c not in ("ativo",) else 55, stretch=False)
            linhas = self.banco.linhas(cad, self.var_busca.get().strip(), 1000)
            for ln in linhas:
                self.grade.insert("", "end", iid=ln["external_id"], values=[k.valor_exibido(c, ln.get(c)) for c in cols])
            total = self.banco.contar(cad)
            self.lbl_total.config(text=f"{k.ROTULOS[cad]}: {total} registro(s)" + (f" · mostrando {len(linhas)}" if len(linhas) < total else ""))
        else:
            cols = k.COLUNAS_RETORNO[grupo]
            self.grade["columns"] = cols
            for c in cols:
                self.grade.heading(c, text=c)
                self.grade.column(c, width=150 if c not in ("serie", "conta_como_real") else 90, stretch=False)
            linhas = self.banco.listar_recebidos(grupo, self.var_busca.get().strip(), 1000)
            for ln in linhas:
                self.grade.insert("", "end", iid=str(ln["id"]), values=[k.valor_exibido(c, ln.get(c)) for c in cols])
            total = self.banco.contar_recebidos(grupo)
            rec = k.TABELA_PARA_RECURSO_RETORNO[grupo]
            rot = str(k.RECURSOS_RETORNO_ERP[rec]["rotulo"])
            self.lbl_total.config(text=f"{rot}: {total} registro(s)" + (f" · mostrando {len(linhas)}" if len(linhas) < total else ""))

        self._atualizar_contexto_dados()

    def _atualizar_contexto_dados(self) -> None:
        if not hasattr(self, "lbl_contexto"):
            return
        grupo = self.var_grupo.get()
        sel = self.grade.selection()
        if grupo == "notas_fiscais_erp":
            if sel:
                self.lbl_contexto.config(text=f"Nota fiscal {sel[0]} · Somente leitura (escrita desabilitada, RN-INF-19): GET /v1/notas-fiscais/{sel[0]}")
            else:
                self.lbl_contexto.config(text="Notas fiscais (ERP): somente leitura (escrita desabilitada, RN-INF-19) · GET /v1/notas-fiscais")
            return
        if grupo != "locais":
            rec = k.TABELA_PARA_RECURSO_RETORNO[grupo]
            if sel:
                self.lbl_contexto.config(text=f"Selecionado: {sel[0]} → Endpoint ERP: GET /v1/{rec}/{sel[0]}")
            else:
                self.lbl_contexto.config(text=f"Recebidos do ERP · Endpoint: GET /v1/{rec}")
            return
        cad = self._cad()
        if sel:
            ext = sel[0]
            ep_url = f"/v1{k.caminho_unitario(cad, ext)}"
            self.lbl_contexto.config(text=f"Selecionado: {ext} → Endpoint unitário (RN-INF-24): PUT / PATCH / DELETE {ep_url}")
        else:
            self.lbl_contexto.config(text=f"Cadastro: {k.ROTULOS[cad]} · Endpoint REST: /v1/{k.RECURSO_REST[cad]}")

    def _selecionado(self) -> dict | None:
        sel = self.grade.selection()
        if not sel:
            messagebox.showinfo("Dados", "Selecione uma linha.")
            return None
        grupo = self.var_grupo.get()
        if grupo == "locais":
            cad = self._cad()
            return next((ln for ln in self.banco.linhas(cad, sel[0], 50) if ln["external_id"] == sel[0]), None)
        return next((ln for ln in self.banco.listar_recebidos(grupo, sel[0], 50) if str(ln["id"]) == sel[0]), None)

    def _novo(self) -> None:
        if self.var_grupo.get() != "locais":
            return
        self._formulario({c: "" for c in k.colunas(self._cad())}, novo=True)

    def _editar(self) -> None:
        grupo = self.var_grupo.get()
        ln = self._selecionado()
        if not ln:
            return
        if grupo == "locais":
            self._formulario(ln, novo=False)
        else:
            self._mostrar_detalhe_recebido(grupo, ln)

    def _mostrar_detalhe_recebido(self, tabela: str, linha: dict) -> None:
        rec = k.TABELA_PARA_RECURSO_RETORNO[tabela]
        rot = str(k.RECURSOS_RETORNO_ERP[rec]["rotulo"])
        linhas_txt = [f"{col}: {k.valor_exibido(col, linha.get(col))}" for col in k.COLUNAS_RETORNO[tabela]]
        if tabela == "notas_fiscais_erp":
            linhas_txt.append("\nNota fiscal autorizada é imutável (RN-INF-19 · somente leitura).")
        messagebox.showinfo(f"Detalhe · {rot}", "\n".join(linhas_txt))

    def _formulario(self, linha: dict, novo: bool) -> None:
        cad = self._cad()
        jan = tk.Toplevel(self)
        jan.title(("Novo · " if novo else "Editar · ") + k.ROTULOS[cad])
        jan.transient(self)
        corpo = ttk.Frame(jan, padding=12)
        corpo.pack(fill="both", expand=True)
        vs: dict[str, tk.StringVar] = {}
        obrig = {c.nome for c in k.CAMPOS[cad] if c.obrigatorio} | {"external_id"}
        cols_form = [col for col in k.colunas(cad) if col != "alterado_em"]
        num_colunas = 3 if len(cols_form) > 36 else (2 if len(cols_form) > 18 else 1)
        linhas_por_col = (len(cols_form) + num_colunas - 1) // num_colunas
        colspan_total = num_colunas * 2
        largura_entry = 22 if num_colunas == 3 else (32 if num_colunas == 2 else 50)
        for i, c in enumerate(cols_form):
            col_bloco = (i // linhas_por_col) if num_colunas > 1 else 0
            row_i = (i % linhas_por_col) if num_colunas > 1 else i
            col_base = col_bloco * 2
            pad_lbl = (14, 6) if col_bloco > 0 else (0, 6)
            ttk.Label(corpo, text=c + (" *" if c in obrig else "")).grid(row=row_i, column=col_base, sticky="w", pady=2, padx=pad_lbl)
            vs[c] = tk.StringVar(value=linha.get(c) or ("1" if c == "ativo" and novo else ""))
            ent = ttk.Entry(corpo, textvariable=vs[c], width=largura_entry)
            ent.grid(row=row_i, column=col_base + 1, sticky="w", pady=2)
            if c == "external_id" and not novo:
                ent.state(["disabled"])
        linha_base = linhas_por_col + 1
        dica = "Booleanos: 1/0 · Listas: BOLETO|PIX · Datas: AAAA-MM-DD · Valores em centavos (2899 = R$ 28,99) · IBGE: codigo_uf (2d) + codigo_municipio (7d)"
        ttk.Label(corpo, text=dica, foreground=CINZA_TXT).grid(row=linha_base, column=0, columnspan=colspan_total, sticky="w", pady=(8, 0))
        var_enviar = tk.BooleanVar(value=False)
        chk = ttk.Checkbutton(
            corpo,
            text="Enviar também via API REST agora (" + ("POST" if novo else "PATCH") + ")",
            variable=var_enviar,
        )
        chk.grid(row=linha_base + 1, column=0, columnspan=colspan_total, sticky="w", pady=(4, 0))
        if self.empresa.modo_api != config.MODO_REST_V1:
            chk.state(["disabled"])

        def gravar() -> None:
            dados = {c: v.get().strip() for c, v in vs.items()}
            _, erros = k.para_registro(cad, dados)
            if erros and not messagebox.askyesno("Conferência", "O ERP vai recusar esta linha:\n\n" + "\n".join(erros) + "\n\nGravar mesmo assim?"):
                return
            self.banco.gravar(cad, dados)
            enviar_agora = bool(var_enviar.get()) and self.empresa.modo_api == config.MODO_REST_V1
            campos_alt = {c for c, val in dados.items() if (linha.get(c) or "") != val}
            jan.destroy()
            self._listar()
            if enviar_agora:
                if novo:
                    self._executar_unitario_post(cad, dados)
                elif campos_alt:
                    self._executar_unitario_patch(cad, dados["external_id"], dados, campos_alt)

        ttk.Button(corpo, text="Gravar", command=gravar).grid(row=linha_base + 2, column=colspan_total - 1, sticky="e", pady=10)

    def _executar_unitario_post(self, cad: str, dados: dict) -> None:
        cli = self._cliente(exigir_rest=True)
        if not cli:
            return

        def rodar() -> None:
            try:
                op = OperadorUnitario(Banco(self.banco.caminho), cli, ao_erro_403=self._enfileirar_403)
                ok, resp, err, erros_fmt = op.criar(cad, dados)
                if erros_fmt:
                    self.fila.put(f"Unitário POST ({k.ROTULOS[cad]}): formato inválido ({'; '.join(erros_fmt)}).")
                elif ok and resp:
                    self.fila.put(f"Unitário POST ({k.ROTULOS[cad]}): {dados['external_id']} criado (HTTP {resp.status}).")
                elif err:
                    self.fila.put(("log_erro", f"Unitário POST ({k.ROTULOS[cad]}): {err.mensagem}"))
            except (ErroRede, ErroModoApi, ValueError) as e:
                self.fila.put(("log_erro", str(e)))
        self._em_fundo(rodar)

    def _executar_unitario_patch(self, cad: str, external_id: str, dados: dict, campos_alterados: set[str]) -> None:
        cli = self._cliente(exigir_rest=True)
        if not cli:
            return

        def rodar() -> None:
            try:
                op = OperadorUnitario(Banco(self.banco.caminho), cli, ao_erro_403=self._enfileirar_403)
                ok, resp, err, erros_fmt = op.atualizar_parcial(cad, external_id, dados, campos_alterados)
                if erros_fmt:
                    self.fila.put(f"Unitário PATCH ({k.ROTULOS[cad]}): formato inválido ({'; '.join(erros_fmt)}).")
                elif ok and resp:
                    self.fila.put(f"Unitário PATCH ({k.ROTULOS[cad]}): {external_id} atualizado (HTTP {resp.status}).")
                elif err:
                    self.fila.put(("log_erro", f"Unitário PATCH ({k.ROTULOS[cad]}): {err.mensagem}"))
            except (ErroRede, ErroModoApi, ValueError) as e:
                self.fila.put(("log_erro", str(e)))
        self._em_fundo(rodar)

    def _enviar_unitario(self) -> None:
        if self.var_grupo.get() != "locais":
            return
        ln = self._selecionado()
        if not ln:
            return
        cad = self._cad()
        cli = self._cliente(exigir_rest=True)
        if not cli:
            return

        def rodar() -> None:
            try:
                op = OperadorUnitario(Banco(self.banco.caminho), cli, ao_erro_403=self._enfileirar_403)
                ok, resp, err, erros_fmt = op.upsert(cad, ln)
                if erros_fmt:
                    self.fila.put(("log_erro", f"Unitário PUT ({k.ROTULOS[cad]}): corrija antes de enviar ({'; '.join(erros_fmt)})."))
                elif ok and resp:
                    self.fila.put(f"Unitário PUT ({k.ROTULOS[cad]}): {ln['external_id']} enviado (HTTP {resp.status}).")
                elif err:
                    self.fila.put(("log_erro", f"Unitário PUT ({k.ROTULOS[cad]}): {err.mensagem}"))
            except (ErroRede, ErroModoApi, ValueError) as e:
                self.fila.put(("log_erro", str(e)))
        self._em_fundo(rodar)

    def _inativar(self) -> None:
        grupo = self.var_grupo.get()
        if grupo == "notas_fiscais_erp":
            messagebox.showwarning("Somente leitura", "Notas fiscais são imutáveis (RN-INF-19) e não podem ser inativadas.")
            return
        ln = self._selecionado()
        if not ln:
            return
        if grupo == "pedidos_erp":
            motivo = simpledialog.askstring("Cancelar pedido", f"Informe o motivo para cancelar o pedido {ln.get('numero_erp') or ln['id']}:")
            if not motivo:
                return
            cli = self._cliente(exigir_rest=True)
            if not cli:
                return

            def rodar_cancel() -> None:
                try:
                    op = OperadorUnitario(Banco(self.banco.caminho), cli, ao_erro_403=self._enfileirar_403)
                    ok, resp, err = op.cancelar_pedido(str(ln["id"]), motivo.strip())
                    if ok:
                        self.fila.put(f"Pedido {ln['id']} cancelado (HTTP {resp.status}).")
                    elif err:
                        self.fila.put(("log_erro", f"Cancelar pedido: {err.mensagem}"))
                except (ErroRede, ErroModoApi) as e:
                    self.fila.put(("log_erro", str(e)))
            self._em_fundo(rodar_cancel)
            return
        if grupo == "titulos_erp":
            ref_tit = ln.get("external_id") or ln["id"]
            if not messagebox.askyesno("Cancelar título", f"Cancelar logicamente o título {ref_tit} no ERP (DELETE /v1/titulos/{{id}})?"):
                return
            cli = self._cliente(exigir_rest=True)
            if not cli:
                return

            def rodar_cancel_tit() -> None:
                try:
                    spec = ep.buscar_endpoint("DELETE", "/v1/titulos/{id}")
                    sim = SimuladorEndpoints(Banco(self.banco.caminho), cli, ao_erro_403=self._enfileirar_403)
                    res = sim.executar(spec, params={"id": str(ln["id"])})
                    if res.ok:
                        self.fila.put(f"Título {ref_tit} cancelado no ERP (HTTP {res.resposta.status}).")
                    elif res.erro:
                        self.fila.put(("log_erro", f"Cancelar título: {res.erro.mensagem}"))
                except (ErroRede, ErroModoApi, ValueError) as e:
                    self.fila.put(("log_erro", str(e)))
            self._em_fundo(rodar_cancel_tit)
            return
        if grupo != "locais":
            return
        cad = self._cad()
        if messagebox.askyesno("Inativar", f"Inativar {ln['external_id']}? O ERP recebe a exclusão lógica (ativo = não)."):
            self.banco.inativar(cad, ln["external_id"])
            self._listar()
            if self.empresa.modo_api == config.MODO_REST_V1 and config.ler_chave(self.empresa.conector_id):
                cli = self._cliente(exigir_rest=True)
                if cli:
                    def rodar_del() -> None:
                        try:
                            op = OperadorUnitario(Banco(self.banco.caminho), cli, ao_erro_403=self._enfileirar_403)
                            ok, resp, err = op.inativar(cad, ln["external_id"])
                            if ok:
                                self.fila.put(f"Unitário DELETE ({k.ROTULOS[cad]}): {ln['external_id']} inativado no ERP (HTTP {resp.status}).")
                            elif err:
                                self.fila.put(("log_erro", f"Unitário DELETE ({k.ROTULOS[cad]}): {err.mensagem}"))
                        except (ErroRede, ErroModoApi, ValueError) as e:
                            self.fila.put(("log_erro", str(e)))
                    self._em_fundo(rodar_del)

    def _abrir_na_aba_endpoints(self) -> None:
        grupo = self.var_grupo.get()
        if grupo == "locais":
            rec = k.RECURSO_REST[self._cad()]
        else:
            rec = k.TABELA_PARA_RECURSO_RETORNO.get(grupo, "pedidos")
        self.var_ep_recurso.set(self._rotulo_combo_ep_recurso(rec))
        self.var_ep_metodo.set("Todos")
        self.var_ep_busca.set("")
        self._listar_endpoints()
        sel = self.grade.selection()
        if sel and self._endpoints_filtrados:
            if grupo == "notas_fiscais_erp":
                alvo = ep.buscar_endpoint("GET", "/v1/notas-fiscais/{id}/xml")
            elif grupo == "titulos_erp":
                alvo = ep.buscar_endpoint("POST", "/v1/titulos/{id}/baixas")
            elif grupo == "pedidos_erp":
                alvo = ep.buscar_endpoint("GET", "/v1/pedidos/{id}/retorno")
            elif grupo == "pre_cadastros_erp":
                alvo = ep.buscar_endpoint("PATCH", "/v1/pre-cadastros/{id}")
            else:
                alvo = next((e for e in self._endpoints_filtrados if "{id}" in e.caminho), self._endpoints_filtrados[0])
            if alvo.id in self.grade_ep.get_children():
                self.grade_ep.selection_set(alvo.id)
                self.grade_ep.see(alvo.id)
                self._ao_selecionar_endpoint()
                if "id" in alvo.parametros_caminho:
                    val_id = k.url_external_id(sel[0]) if grupo == "locais" else sel[0]
                    self.var_ep_param1.set(val_id)
                    self._atualizar_url_endpoint()
        self.abas.select(self.aba_endpoints)

    def _excluir(self) -> None:
        if self.var_grupo.get() != "locais":
            return
        ln = self._selecionado()
        if ln and messagebox.askyesno("Excluir", f"Excluir {ln['external_id']} só do banco simulado?\nNo ERP ele continua; para tirar de lá, use Inativar."):
            self.banco.excluir(self._cad(), ln["external_id"])
            self._listar()

    def _conferir(self) -> None:
        if self.var_grupo.get() != "locais":
            return
        cad = self._cad()
        problemas: dict[str, int] = {}
        total = 0
        for ln in self.banco.linhas(cad, "", 10**9):
            _, erros = k.para_registro(cad, ln)
            total += 1
            for e in erros:
                problemas[e] = problemas.get(e, 0) + 1
        if not problemas:
            messagebox.showinfo("Conferência", f"{k.ROTULOS[cad]}: {total} linha(s) no formato do ERP.")
        else:
            messagebox.showwarning("Conferência", f"{k.ROTULOS[cad]}: problemas em {total} linha(s):\n\n" + "\n".join(f"{n} × {e}" for e, n in sorted(problemas.items())))

    def _importar_pasta(self) -> None:
        pasta = self.empresa.pasta_csv
        if not pasta.exists():
            messagebox.showwarning("Importar", f"Pasta não encontrada: {pasta}")
            return
        res = self.banco.importar_pasta(pasta)
        txt = "; ".join(f"{k.ROTULOS[c]}: {r['novas']} novas, {r['alteradas']} alteradas" for c, r in res.items() if r["novas"] or r["alteradas"])
        self._log("Importação da pasta: " + (txt or "nada mudou"))
        self._listar()

    def _exportar(self) -> None:
        if self.var_grupo.get() != "locais":
            return
        pasta = filedialog.askdirectory(title="Exportar os CSV para…")
        if pasta:
            n = sum(self.banco.exportar_csv(c, Path(pasta) / f"{c}.csv") for c in k.ORDEM)
            self._log(f"Exportados {n} registros para {pasta}.")

    # ------------------------------------------------------------------------------------------------------- Integração
    def _montar_integracao(self) -> None:
        f = self.aba_integ
        topo = ttk.Frame(f)
        topo.pack(fill="x", pady=(0, 8))
        self.lbl_titulo_integ = ttk.Label(topo, text="Integração com o Macuxi ERP", style="Titulo.TLabel")
        self.lbl_titulo_integ.pack(side="left")

        badges = ttk.Frame(topo)
        badges.pack(side="right")
        self.lbl_modo_badge = ttk.Label(badges, text="", style="Badge.TLabel")
        self.lbl_modo_badge.pack(side="left", padx=6)
        self.lbl_conector_badge = ttk.Label(badges, text="", foreground=CINZA_TXT)
        self.lbl_conector_badge.pack(side="left", padx=6)
        self.lbl_chave_badge = ttk.Label(badges, text="", font=("Consolas", 9, "bold"), foreground=AZUL)
        self.lbl_chave_badge.pack(side="left", padx=(6, 0))

        # Painel duplo superior: Quadro de permissões (esq) + Caixa amigável HTTP 403 (dir)
        superior = ttk.Frame(f)
        superior.pack(fill="x", pady=(0, 8))
        superior.columnconfigure(0, weight=3)
        superior.columnconfigure(1, weight=2)

        q_perm = ttk.LabelFrame(superior, text="Quadro de permissões da chave", padding=8)
        q_perm.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        total_rec = len(k.RECURSOS_CADASTROS_REST) + len(k.RECURSOS_RETORNO_ERP)
        self.lbl_resumo_perm = ttk.Label(q_perm, text=f"Clique em 'Testar conexão e permissões' para consultar os {total_rec} recursos.", foreground=CINZA_TXT)
        self.lbl_resumo_perm.pack(anchor="w", pady=(0, 4))

        wrap_perm = ttk.Frame(q_perm)
        wrap_perm.pack(fill="both", expand=True)
        cols_p = ("recurso", "tipo", "ler", "situacao")
        self.grade_perm = ttk.Treeview(wrap_perm, columns=cols_p, show="headings", height=7, selectmode="browse")
        for col, tit, larg in [
            ("recurso", "Recurso REST", 165),
            ("tipo", "Tipo", 90),
            ("ler", "Leitura", 55),
            ("situacao", "Situação no teste", 220),
        ]:
            self.grade_perm.heading(col, text=tit)
            self.grade_perm.column(col, width=larg, stretch=(col == "situacao"))
        self.grade_perm.tag_configure("ok", foreground=VERDE)
        self.grade_perm.tag_configure("erro", foreground=VERMELHO)
        sp = ttk.Scrollbar(wrap_perm, orient="vertical", command=self.grade_perm.yview)
        self.grade_perm.configure(yscrollcommand=sp.set)
        self.grade_perm.pack(side="left", fill="both", expand=True)
        sp.pack(side="right", fill="y")

        self.quadro_403 = ttk.LabelFrame(superior, text="Diagnóstico de permissão (HTTP 403)", padding=8)
        self.quadro_403.grid(row=0, column=1, sticky="nsew", padx=(8, 0))
        self.lbl_403_titulo = ttk.Label(self.quadro_403, text="Nenhum bloqueio HTTP 403 nesta sessão.", style="OkTitulo.TLabel", wraplength=400)
        self.lbl_403_titulo.pack(anchor="w")
        self.lbl_403_endpoint = ttk.Label(self.quadro_403, text="", wraplength=400)
        self.lbl_403_endpoint.pack(anchor="w", pady=(4, 0))
        self.lbl_403_escopo = ttk.Label(self.quadro_403, text="", font=("Consolas", 9, "bold"), foreground=VERMELHO, wraplength=400)
        self.lbl_403_escopo.pack(anchor="w", pady=(2, 0))
        self.lbl_403_passos = ttk.Label(self.quadro_403, text="", justify="left", wraplength=400)
        self.lbl_403_passos.pack(anchor="w", pady=(6, 0))
        self.lbl_403_reqid = ttk.Label(self.quadro_403, text="", foreground=CINZA_TXT, wraplength=400)
        self.lbl_403_reqid.pack(anchor="w", pady=(6, 0))
        ttk.Label(
            self.quadro_403,
            text="Segurança (Regra 1): nenhum valor da chave nem corpo da requisição é exibido ou gravado.",
            foreground=CINZA_TXT,
            wraplength=400,
        ).pack(anchor="w", side="bottom", pady=(6, 0))

        linha_estado = ttk.Frame(f)
        linha_estado.pack(fill="x", pady=(0, 2))
        self.lbl_estado = ttk.Label(linha_estado, text="Estado: parado.")
        self.lbl_estado.pack(side="left")

        linha_opcoes = ttk.Frame(f)
        linha_opcoes.pack(fill="x", pady=(0, 4))
        self.var_zerar_bap = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            linha_opcoes,
            text="Zerar banco local antes de importar da BAP Central",
            variable=self.var_zerar_bap,
        ).pack(side="left")
        self.lbl_auto_info = ttk.Label(linha_opcoes, text="", foreground=CINZA_TXT)
        self.lbl_auto_info.pack(side="right")

        quadro_log = ttk.Frame(f)
        quadro_log.pack(fill="both", expand=True, pady=(0, 8))
        self.txt = tk.Text(quadro_log, height=12, wrap="word", state="disabled", font=("Consolas", 10))
        self.txt.tag_configure("erro", foreground=VERMELHO)
        slog = ttk.Scrollbar(quadro_log, orient="vertical", command=self.txt.yview)
        self.txt.configure(yscrollcommand=slog.set)
        self.txt.pack(side="left", fill="both", expand=True)
        slog.pack(side="right", fill="y")

        # Barra única no rodapé (todos os botões juntos e sem corte)
        rodape = ttk.Frame(f)
        rodape.pack(fill="x")
        self.bt_bap_central = ttk.Button(
            rodape,
            text="BAP Central → ERP",
            command=self._sincronizar_bap_central,
        )
        self.bt_bap_central.pack(side="left")
        self.bt_pacote_vm = ttk.Button(
            rodape,
            text="Pacote VM",
            command=self._gerar_pacote_vm,
        )
        self.bt_pacote_vm.pack(side="left", padx=4)
        self.bt_enviar = ttk.Button(rodape, text="Enviar cadastros", command=self._enviar)
        self.bt_enviar.pack(side="left", padx=4)
        self.bt_receber = ttk.Button(rodape, text="Receber ERP", command=self._receber)
        self.bt_receber.pack(side="left", padx=4)
        self.bt_testar = ttk.Button(rodape, text="Testar conexão", command=self._testar)
        self.bt_testar.pack(side="left", padx=4)
        ttk.Button(rodape, text="Pendências", command=self._pendencias).pack(side="left", padx=4)
        self.bt_auto = ttk.Button(rodape, text="Auto", command=self._alternar_auto)
        self.bt_auto.pack(side="left", padx=4)
        ttk.Button(rodape, text="Parar", command=self._parar).pack(side="right")

    def _mostrar_erro_403(self, erro: ErroAmigavel | None) -> None:
        if erro is None:
            self.lbl_403_titulo.config(text="Nenhum bloqueio HTTP 403 nesta sessão.", style="OkTitulo.TLabel")
            self.lbl_403_endpoint.config(text="")
            self.lbl_403_escopo.config(text="")
            self.lbl_403_passos.config(text="")
            self.lbl_403_reqid.config(text="")
            return
        self.lbl_403_titulo.config(
            text=f"Permissão bloqueada pelo Macuxi ERP (HTTP 403 · {erro.codigo or 'ESCOPO_INSUFICIENTE'})",
            style="Erro403Titulo.TLabel",
        )
        self.lbl_403_endpoint.config(text=f"Endpoint chamado: {erro.endpoint or '-'}")
        escopo_txt = f"Escopo exigido: {erro.escopo_requerido}" if erro.escopo_requerido else erro.mensagem
        self.lbl_403_escopo.config(text=escopo_txt)
        self.lbl_403_passos.config(text="\n".join(erro.passos) if erro.passos else erro.dica)
        self.lbl_403_reqid.config(text=f"Request ID: {erro.request_id}" if erro.request_id else "")

    def _atualizar_quadro_permissoes(self, resultado: dict) -> None:
        self.grade_perm.delete(*self.grade_perm.get_children())
        permissoes = resultado.get("permissoes") or []
        liberados = sum(1 for p in permissoes if p.get("liberado"))
        total = len(permissoes)
        if total:
            self.lbl_resumo_perm.config(text=f"{liberados}/{total} recursos liberados · último teste: {datetime.now():%d/%m/%Y %H:%M:%S}")
        for idx, p in enumerate(permissoes):
            tag = "ok" if p.get("liberado") else "erro"
            icone = "✔" if p.get("liberado") else "✖"
            self.grade_perm.insert(
                "", "end", iid=str(idx),
                values=(p["endpoint"], p["tipo"], icone, p["situacao"]),
                tags=(tag,),
            )
        erros_403 = resultado.get("erros_403") or []
        if erros_403:
            self._mostrar_erro_403(erros_403[0])
        else:
            self._mostrar_erro_403(None)

    def _enfileirar_403(self, erro: ErroAmigavel) -> None:
        self.fila.put(("erro_403", erro))

    def _cliente(self, exigir_rest: bool = False) -> ClienteApi | None:
        chave = config.ler_chave(self.empresa.conector_id)
        if not chave:
            messagebox.showwarning("Chave", "Informe a chave da API na aba Empresa e clique em Salvar configurações.")
            return None
        if exigir_rest and self.empresa.modo_api != config.MODO_REST_V1:
            messagebox.showwarning("Modo da API", "Esta operação requer o modo API REST (/v1). Altere na aba Empresa e salve.")
            return None
        return ClienteApi(self.empresa.erp_url, self.empresa.conector_id, chave, modo_api=self.empresa.modo_api)

    def _em_fundo(self, alvo) -> None:
        threading.Thread(target=alvo, daemon=True).start()

    def _testar(self) -> None:
        cli = self._cliente()
        if not cli:
            return

        def rodar() -> None:
            try:
                res = cli.testar_permissoes()
                if not res["sinal_ok"]:
                    erro = res.get("erro_sinal")
                    msg = erro.mensagem if erro else explicar(res["sinal"])
                    self.fila.put(("log_erro", f"Conexão recusada: {msg}"))
                    if erro and erro.status == 403:
                        self.fila.put(("erro_403", erro))
                    return
                self.fila.put(f"Conexão OK: POST {cli.prefixo}/sinal → HTTP 200 (conector {cli.conector_id} ativo).")
                if cli.modo_api == config.MODO_REST_V1:
                    self.fila.put(("permissoes", res))
                    total = len(res["permissoes"])
                    lib = sum(1 for p in res["permissoes"] if p["liberado"])
                    self.fila.put(f"Permissões conferidas: {lib}/{total} recursos liberados.")
            except ErroRede as e:
                self.fila.put(("log_erro", str(e)))
        self._em_fundo(rodar)

    def _pendencias(self) -> None:
        cli = self._cliente()
        if not cli:
            return

        def rodar() -> None:
            try:
                linhas = []
                for c in k.ORDEM:
                    r = cli.cursor(c)
                    if r.status != 200:
                        self.fila.put(("log_erro", f"{k.ROTULOS[c]}: {explicar(r, recurso=k.recurso_rest(c), acao='ler')}"))
                        return
                    linhas.append(f"{k.ROTULOS[c]}: {self.banco.pendentes(c, (r.json or {}).get('cursor'))} a enviar")
                self.fila.put("Pendências: " + " · ".join(linhas))
            except ErroRede as e:
                self.fila.put(("log_erro", str(e)))
        self._em_fundo(rodar)

    def _pasta_bap_central_ativa(self) -> str:
        pasta = (
            self.vars["pasta_bap_central"].get().strip()
            if hasattr(self, "vars") and "pasta_bap_central" in self.vars
            else self.empresa.pasta_bap_central
        )
        if not pasta:
            pasta = filedialog.askdirectory(title="Selecione a pasta da BAP Central (com RELATORIOS/DADOS)") or ""
            if pasta:
                self.empresa.pasta_bap_central = pasta
                if hasattr(self, "vars") and "pasta_bap_central" in self.vars:
                    self.vars["pasta_bap_central"].set(pasta)
                config.salvar(self.empresa)
        return pasta

    def _repo_bap_central_ativo(self) -> str:
        return (
            self.vars["repo_bap_central"].get().strip()
            if hasattr(self, "vars") and "repo_bap_central" in self.vars
            else self.empresa.repo_bap_central
        )

    def _atualizar_repo_bap_ao_abrir(self) -> None:
        pasta = (self.empresa.pasta_bap_central or "").strip()
        repo = (self.empresa.repo_bap_central or "").strip()
        if not pasta or not (repo or (Path(pasta) / ".git").exists()):
            return

        def rodar() -> None:
            try:
                garantir_repo_bap_central(pasta, url_repo=repo, aviso=self.fila.put)
            except Exception as e:  # noqa: BLE001
                self.fila.put(("log_erro", f"BAP Central (Git ao abrir): {e}"))
        self._em_fundo(rodar)

    def _sincronizar_bap_central(self) -> None:
        if self.rodando:
            return
        pasta = self._pasta_bap_central_ativa()
        if not pasta:
            return
        repo = self._repo_bap_central_ativo()
        cli = self._cliente()
        if not cli:
            return
        zerar_local = bool(self.var_zerar_bap.get())
        self.rodando = True
        self.sinc_bap = SincronizadorBapCentral(
            Banco(self.banco.caminho),
            cli,
            pasta,
            url_repo_bap_central=repo,
            aviso=self.fila.put,
            ao_erro_403=self._enfileirar_403,
        )

        def rodar() -> None:
            try:
                res = self.sinc_bap.executar(
                    zerar_local=zerar_local,
                    enviar_erp=True,
                    salvar_pacote_vm=True,
                    codigo_empresa=self.empresa.codigo_empresa_erp or "AM2808",
                )
                envio = res.get("envio") or {}
                parados = envio.get("parados") or []
                self.fila.put(
                    "BAP Central → ERP concluído."
                    + (f" Parados: {', '.join(k.ROTULOS[c] for c in parados)}." if parados else "")
                )
            except (ErroRede, FileNotFoundError, ValueError) as e:
                self.fila.put(("log_erro", f"BAP Central → ERP: {e}"))
            finally:
                self.rodando = False
        self._em_fundo(rodar)

    def _gerar_pacote_vm(self) -> None:
        if self.rodando:
            return
        pasta = self._pasta_bap_central_ativa()
        if not pasta:
            return
        repo = self._repo_bap_central_ativo()
        cod_emp = self.empresa.codigo_empresa_erp or "AM2808"
        self.rodando = True

        def rodar() -> None:
            try:
                if repo or (Path(pasta) / ".git").exists():
                    garantir_repo_bap_central(pasta, url_repo=repo, aviso=self.fila.put)
                self.fila.put(f"Gerando pacote privado da VM a partir de: {pasta}")
                ext = extrair_bap_central(pasta)
                destino = config.pasta_dados() / "carga_vm" / f"pacote_vm_{cod_emp.lower()}.json"
                salvo = gravar_pacote_vm(ext, destino, codigo_empresa=cod_emp)
                r = ext.resumo_contagens()
                self.fila.put(
                    f"Pacote da VM pronto (fora do Git): {salvo}\n"
                    f"  Hierarquia: {r['hierarquia_pessoas']} pessoas · Pedidos: {r['pedidos_historicos']} · "
                    f"Notas: {r['notas_historicas']} · Títulos: {r['titulos_historicos']}\n"
                    f"  Na VM do ERP rode: node implantar_vm_thathyany.mjs --empresa {cod_emp} --pacote {salvo.name} --seco"
                )
            except (FileNotFoundError, ValueError) as e:
                self.fila.put(("log_erro", f"Pacote VM: {e}"))
            finally:
                self.rodando = False
        self._em_fundo(rodar)

    def _enviar(self) -> None:
        if self.rodando:
            return
        cli = self._cliente()
        if not cli:
            return
        self.rodando = True
        self.sinc = Sincronizador(
            Banco(self.banco.caminho), cli, aviso=self.fila.put, ao_erro_403=self._enfileirar_403
        )

        def rodar() -> None:
            try:
                self.fila.put(f"Sincronização de cadastros iniciada ({cli.prefixo}).")
                res = self.sinc.rodada()
                self.fila.put("Envio concluído." + (f" Parados: {', '.join(k.ROTULOS[c] for c in res['parados'])}." if res["parados"] else ""))
            except ErroRede as e:
                self.fila.put(("log_erro", str(e)))
            finally:
                self.rodando = False
        self._em_fundo(rodar)

    def _receber(self) -> None:
        if self.rodando:
            return
        cli = self._cliente(exigir_rest=True)
        if not cli:
            return
        self.rodando = True
        self.sinc_receb = SincronizadorRecebimento(
            Banco(self.banco.caminho), cli, aviso=self.fila.put, ao_erro_403=self._enfileirar_403
        )

        def rodar() -> None:
            try:
                self.fila.put("Recebimento de pedidos, pré-cadastros e notas fiscais iniciado.")
                res = self.sinc_receb.rodada()
                self.fila.put(("recebidos", res))
                if res["bloqueados"]:
                    self.fila.put(("log_erro", f"Recebimento concluído com bloqueio/erro em: {', '.join(res['bloqueados'])}."))
                else:
                    self.fila.put("Recebimento concluído sem bloqueios.")
            except (ErroRede, ErroModoApi) as e:
                self.fila.put(("log_erro", str(e)))
            finally:
                self.rodando = False
        self._em_fundo(rodar)

    def _alternar_auto(self) -> None:
        self.automatico = not self.automatico
        self.bt_auto.config(text="Desligar auto" if self.automatico else "Auto")
        self._atualizar_cabecalhos_modo()
        self._log(f"Envio automático {'ligado' if self.automatico else 'desligado'} (a cada {self.empresa.intervalo_min} min).")
        if self.automatico:
            self._tique()

    def _tique(self) -> None:
        if not self.automatico:
            return
        self._enviar()
        self.after(max(1, int(self.empresa.intervalo_min)) * 60_000, self._tique)

    def _parar(self) -> None:
        self.automatico = False
        self.bt_auto.config(text="Auto")
        self._atualizar_cabecalhos_modo()
        if self.sinc:
            self.sinc.cancelado = True
        if self.sinc_receb:
            self.sinc_receb.cancelado = True
        if self.sinc_bap:
            self.sinc_bap.cancelar()
        if self.sim_ep:
            self.sim_ep.cancelado = True
        self._log("Parada pedida: a operação em andamento termina no ERP; nada novo é enviado.")

    # ------------------------------------------------------------------------------------------------------- Endpoints
    def _rotulo_combo_ep_recurso(self, rec: str) -> str:
        if rec == "todos":
            return f"Todos os recursos ({len(ep.CATALOGO_ENDPOINTS_REST)})"
        qtd = sum(1 for e in ep.CATALOGO_ENDPOINTS_REST if e.recurso == rec)
        rot = ep.ROTULOS_GRUPOS_ENDPOINTS.get(rec, rec)
        return f"{rot} ({qtd})"

    def _recurso_combo_ep(self) -> str:
        val = self.var_ep_recurso.get() if hasattr(self, "var_ep_recurso") else ""
        if not val or val.startswith("Todos"):
            return "todos"
        for rec in ep.GRUPOS_ENDPOINTS:
            if val == rec or val == self._rotulo_combo_ep_recurso(rec):
                return rec
        return "todos"

    def _montar_endpoints(self) -> None:
        f = self.aba_endpoints
        topo = ttk.Frame(f)
        topo.pack(fill="x", pady=(0, 6))
        ttk.Label(topo, text="Simulador de Endpoints da API REST Central (/v1)", style="Titulo.TLabel").pack(side="left")
        self.lbl_ep_placar = ttk.Label(
            topo,
            text=f"OpenAPI 3.1.0 · {len({e.caminho for e in ep.CATALOGO_ENDPOINTS_REST})} caminhos · {len(ep.CATALOGO_ENDPOINTS_REST)} operações",
            style="Badge.TLabel",
        )
        self.lbl_ep_placar.pack(side="right")

        # Filtros no topo (sem botões de ação no topo)
        filtros = ttk.Frame(f)
        filtros.pack(fill="x", pady=(0, 6))
        ttk.Label(filtros, text="Recurso:").pack(side="left")
        opcoes_rec = [self._rotulo_combo_ep_recurso("todos")] + [
            self._rotulo_combo_ep_recurso(r) for r in ep.GRUPOS_ENDPOINTS
        ]
        self.var_ep_recurso = tk.StringVar(value=opcoes_rec[0])
        cb_rec = ttk.Combobox(filtros, textvariable=self.var_ep_recurso, values=opcoes_rec, state="readonly", width=32)
        cb_rec.pack(side="left", padx=6)
        cb_rec.bind("<<ComboboxSelected>>", lambda _e: self._listar_endpoints())

        ttk.Label(filtros, text="Método:").pack(side="left", padx=(8, 0))
        self.var_ep_metodo = tk.StringVar(value="Todos")
        cb_met = ttk.Combobox(
            filtros, textvariable=self.var_ep_metodo, values=["Todos", "GET", "POST", "PATCH", "PUT", "DELETE"],
            state="readonly", width=10,
        )
        cb_met.pack(side="left", padx=6)
        cb_met.bind("<<ComboboxSelected>>", lambda _e: self._listar_endpoints())

        ttk.Label(filtros, text="Buscar:").pack(side="left", padx=(8, 0))
        self.var_ep_busca = tk.StringVar()
        ent_ep = ttk.Entry(filtros, textvariable=self.var_ep_busca, width=34)
        ent_ep.pack(side="left", padx=6, fill="x", expand=True)
        ent_ep.bind("<KeyRelease>", lambda _e: self._listar_endpoints())
        self.lbl_ep_cont = ttk.Label(filtros, text="", foreground=CINZA_TXT)
        self.lbl_ep_cont.pack(side="right", padx=(8, 0))

        # Corpo dividido horizontalmente (catálogo à esquerda, executor à direita)
        corpo = ttk.Frame(f)
        corpo.pack(fill="both", expand=True)
        corpo.columnconfigure(0, weight=1, uniform="ep_split")
        corpo.columnconfigure(1, weight=1, uniform="ep_split")
        corpo.rowconfigure(0, weight=1)

        esq = ttk.LabelFrame(corpo, text="Catálogo oficial de endpoints (Macuxi ERP /v1)", padding=6)
        esq.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        esq.rowconfigure(0, weight=1)
        esq.columnconfigure(0, weight=1)

        cols_ep = ("metodo", "caminho", "escopo", "http", "tempo")
        self.grade_ep = ttk.Treeview(esq, columns=cols_ep, show="headings", selectmode="browse")
        for col, tit, larg in [
            ("metodo", "Método", 58),
            ("caminho", "Endpoint", 230),
            ("escopo", "Escopo", 130),
            ("http", "HTTP", 64),
            ("tempo", "Tempo", 58),
        ]:
            self.grade_ep.heading(col, text=tit)
            self.grade_ep.column(col, width=larg, stretch=(col == "caminho"))
        self.grade_ep.tag_configure("ok", foreground=VERDE)
        self.grade_ep.tag_configure("erro", foreground=VERMELHO)
        self.grade_ep.tag_configure("alerta", foreground=AMBAR)
        sy_ep = ttk.Scrollbar(esq, orient="vertical", command=self.grade_ep.yview)
        sx_ep = ttk.Scrollbar(esq, orient="horizontal", command=self.grade_ep.xview)
        self.grade_ep.configure(yscrollcommand=sy_ep.set, xscrollcommand=sx_ep.set)
        self.grade_ep.grid(row=0, column=0, sticky="nsew")
        sy_ep.grid(row=0, column=1, sticky="ns")
        sx_ep.grid(row=1, column=0, sticky="ew")
        self.grade_ep.bind("<<TreeviewSelect>>", lambda _e: self._ao_selecionar_endpoint())

        dir_ = ttk.LabelFrame(corpo, text="Executor do endpoint selecionado", padding=8)
        dir_.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        dir_.columnconfigure(1, weight=1)
        dir_.rowconfigure(6, weight=1)
        dir_.rowconfigure(8, weight=1)

        self.lbl_ep_titulo = ttk.Label(dir_, text="Selecione um endpoint na lista.", style="Subtitulo.TLabel")
        self.lbl_ep_titulo.grid(row=0, column=0, columnspan=2, sticky="w")
        self.lbl_ep_meta = ttk.Label(dir_, text="", foreground=CINZA_TXT, wraplength=540, justify="left")
        self.lbl_ep_meta.grid(row=1, column=0, columnspan=2, sticky="w", pady=(2, 6))

        self.lbl_ep_p1 = ttk.Label(dir_, text="Parâmetro {id}:")
        self.lbl_ep_p1.grid(row=2, column=0, sticky="w", pady=2, padx=(0, 8))
        self.var_ep_param1 = tk.StringVar()
        self.ent_ep_param1 = ttk.Entry(dir_, textvariable=self.var_ep_param1)
        self.ent_ep_param1.grid(row=2, column=1, sticky="ew", pady=2)
        self.ent_ep_param1.bind("<KeyRelease>", lambda _e: self._atualizar_url_endpoint())

        self.lbl_ep_p2 = ttk.Label(dir_, text="Parâmetro 2:")
        self.lbl_ep_p2.grid(row=3, column=0, sticky="w", pady=2, padx=(0, 8))
        self.var_ep_param2 = tk.StringVar()
        self.ent_ep_param2 = ttk.Entry(dir_, textvariable=self.var_ep_param2)
        self.ent_ep_param2.grid(row=3, column=1, sticky="ew", pady=2)
        self.ent_ep_param2.bind("<KeyRelease>", lambda _e: self._atualizar_url_endpoint())

        ttk.Label(dir_, text="Query string:").grid(row=4, column=0, sticky="w", pady=2, padx=(0, 8))
        self.var_ep_query = tk.StringVar()
        self.ent_ep_query = ttk.Entry(dir_, textvariable=self.var_ep_query)
        self.ent_ep_query.grid(row=4, column=1, sticky="ew", pady=2)
        self.ent_ep_query.bind("<KeyRelease>", lambda _e: self._atualizar_url_endpoint())

        ttk.Label(dir_, text="URL final:").grid(row=5, column=0, sticky="w", pady=2, padx=(0, 8))
        self.lbl_ep_url = ttk.Label(dir_, text="", foreground=AZUL, font=("Consolas", 9), wraplength=440)
        self.lbl_ep_url.grid(row=5, column=1, sticky="w", pady=2)

        q_req = ttk.Frame(dir_)
        q_req.grid(row=6, column=0, columnspan=2, sticky="nsew", pady=(6, 4))
        q_req.rowconfigure(1, weight=1)
        q_req.columnconfigure(0, weight=1)
        self.lbl_ep_corpo = ttk.Label(q_req, text="Corpo JSON da requisição:")
        self.lbl_ep_corpo.grid(row=0, column=0, sticky="w")
        self.txt_ep_corpo = tk.Text(q_req, height=7, wrap="none", font=("Consolas", 9))
        s_req = ttk.Scrollbar(q_req, orient="vertical", command=self.txt_ep_corpo.yview)
        self.txt_ep_corpo.configure(yscrollcommand=s_req.set)
        self.txt_ep_corpo.grid(row=1, column=0, sticky="nsew")
        s_req.grid(row=1, column=1, sticky="ns")

        self.lbl_ep_resp_status = ttk.Label(dir_, text="Resposta: ainda não executado.", foreground=CINZA_TXT)
        self.lbl_ep_resp_status.grid(row=7, column=0, columnspan=2, sticky="w", pady=(4, 2))

        q_resp = ttk.Frame(dir_)
        q_resp.grid(row=8, column=0, columnspan=2, sticky="nsew")
        q_resp.rowconfigure(0, weight=1)
        q_resp.columnconfigure(0, weight=1)
        self.txt_ep_resp = tk.Text(q_resp, height=8, wrap="word", state="disabled", font=("Consolas", 9))
        s_resp = ttk.Scrollbar(q_resp, orient="vertical", command=self.txt_ep_resp.yview)
        self.txt_ep_resp.configure(yscrollcommand=s_resp.set)
        self.txt_ep_resp.grid(row=0, column=0, sticky="nsew")
        s_resp.grid(row=0, column=1, sticky="ns")

        # Barra única no rodapé (ações à esquerda, limpar à direita)
        qtd_leitura = sum(1 for e in ep.CATALOGO_ENDPOINTS_REST if e.eh_leitura)
        rodape = ttk.Frame(f)
        rodape.pack(fill="x", pady=(6, 0))
        self.bt_ep_exec = ttk.Button(rodape, text="Executar endpoint", command=self._executar_endpoint_selecionado)
        self.bt_ep_exec.pack(side="left")
        ttk.Button(rodape, text="Preencher exemplo", command=self._preencher_exemplo_endpoint).pack(side="left", padx=6)
        self.bt_ep_todos_get = ttk.Button(
            rodape, text=f"Simular todos · Leitura ({qtd_leitura})", command=lambda: self._simular_todos_endpoints(True)
        )
        self.bt_ep_todos_get.pack(side="left", padx=6)
        self.bt_ep_todos_full = ttk.Button(
            rodape, text=f"Simular todos · Ciclo completo ({len(ep.CATALOGO_ENDPOINTS_REST)})",
            command=lambda: self._simular_todos_endpoints(False),
        )
        self.bt_ep_todos_full.pack(side="left", padx=6)
        self.bt_ep_salvar_arq = ttk.Button(rodape, text="Salvar XML / DANFE…", command=self._salvar_resposta_binaria_endpoint)
        self.bt_ep_salvar_arq.pack(side="left", padx=6)
        self.bt_ep_salvar_arq.state(["disabled"])
        ttk.Button(rodape, text="Limpar resultados", command=self._limpar_resultados_endpoints).pack(side="right")

        self._listar_endpoints()

    def _listar_endpoints(self) -> None:
        rec = self._recurso_combo_ep()
        met = self.var_ep_metodo.get() if hasattr(self, "var_ep_metodo") else "Todos"
        busca = self.var_ep_busca.get().strip().lower() if hasattr(self, "var_ep_busca") else ""
        sel_anterior = self.grade_ep.selection()[0] if self.grade_ep.selection() else None

        self._endpoints_filtrados = []
        self.grade_ep.delete(*self.grade_ep.get_children())
        for spec in ep.CATALOGO_ENDPOINTS_REST:
            if rec != "todos" and spec.recurso != rec:
                continue
            if met != "Todos" and spec.metodo != met:
                continue
            if busca and busca not in spec.caminho_completo.lower() and busca not in spec.escopo.lower() and busca not in spec.resumo.lower():
                continue
            self._endpoints_filtrados.append(spec)
            res = self._resultados_endpoints.get(spec.id)
            http_txt, tempo_txt, tag = self._formatar_status_ep(res)
            esc_txt = spec.escopo or ("público" if spec.publico else "autenticado")
            self.grade_ep.insert(
                "", "end", iid=spec.id,
                values=(spec.metodo, spec.caminho_completo, esc_txt, http_txt, tempo_txt),
                tags=(tag,) if tag else (),
            )
        self.lbl_ep_cont.config(text=f"Mostrando {len(self._endpoints_filtrados)} de {len(ep.CATALOGO_ENDPOINTS_REST)}")
        if sel_anterior and sel_anterior in self.grade_ep.get_children():
            self.grade_ep.selection_set(sel_anterior)
        elif self._endpoints_filtrados:
            primeiro_id = self._endpoints_filtrados[0].id
            self.grade_ep.selection_set(primeiro_id)
            self._ao_selecionar_endpoint()

    def _formatar_status_ep(self, res: ResultadoSimulacaoEndpoint | None) -> tuple[str, str, str]:
        if res is None:
            return "—", "—", ""
        st = res.resposta.status
        tempo = f"{res.latencia_ms} ms"
        if res.ok:
            if res.spec.tipo_resposta == "xml":
                return f"{st} XML", tempo, "ok"
            if res.spec.tipo_resposta == "pdf":
                return f"{st} PDF", tempo, "ok"
            return f"{st} OK" if st == 200 else str(st), tempo, "ok"
        if st in (404, 409, 412, 422):
            return str(st), tempo, "alerta"
        return str(st), tempo, "erro"

    def _ao_selecionar_endpoint(self) -> None:
        sel = self.grade_ep.selection()
        if not sel:
            return
        spec = ep.ENDPOINTS_POR_ID.get(sel[0])
        if not spec:
            return
        self._endpoint_atual = spec
        esc = spec.escopo or ("público" if spec.publico else "autenticado")
        badge_ro = " · Somente leitura (RN-INF-19)" if spec.somente_leitura else ""
        badge_idem = " · Idempotency-Key automática" if spec.idempotencia == "obrigatoria" else ""
        self.lbl_ep_titulo.config(text=f"{spec.metodo}  {spec.caminho_completo}")
        self.lbl_ep_meta.config(text=f"{spec.resumo}\nEscopo: {esc} · Módulo: {spec.modulo or 'público'}{badge_ro}{badge_idem}")

        self._preencher_exemplo_endpoint()
        res = self._resultados_endpoints.get(spec.id)
        self._exibir_resultado_endpoint(res)

    def _preencher_exemplo_endpoint(self) -> None:
        spec = self._endpoint_atual
        if not spec:
            return
        params, query, corpo = ep.gerar_exemplo_endpoint(
            spec, banco=self.banco, conector_id=self.empresa.conector_id, versao_simulador=VERSAO_SIMULADOR,
        )
        p_nomes = spec.parametros_caminho
        if len(p_nomes) >= 1:
            self.lbl_ep_p1.config(text=f"Parâmetro {{{p_nomes[0]}}}:")
            self.ent_ep_param1.state(["!disabled"])
            self.var_ep_param1.set(params.get(p_nomes[0], ""))
        else:
            self.lbl_ep_p1.config(text="Parâmetro 1:")
            self.var_ep_param1.set("")
            self.ent_ep_param1.state(["disabled"])

        if len(p_nomes) >= 2:
            self.lbl_ep_p2.config(text=f"Parâmetro {{{p_nomes[1]}}}:")
            self.ent_ep_param2.state(["!disabled"])
            self.var_ep_param2.set(params.get(p_nomes[1], ""))
        else:
            self.lbl_ep_p2.config(text="Parâmetro 2:")
            self.var_ep_param2.set("")
            self.ent_ep_param2.state(["disabled"])

        self.var_ep_query.set(query)
        self.txt_ep_corpo.config(state="normal")
        self.txt_ep_corpo.delete("1.0", "end")
        if spec.tem_corpo and corpo is not None:
            self.lbl_ep_corpo.config(text="Corpo JSON da requisição (editável):")
            self.txt_ep_corpo.insert("1.0", json.dumps(corpo, ensure_ascii=False, indent=2))
        else:
            self.lbl_ep_corpo.config(text="Corpo JSON da requisição (não utilizado neste método):")
            self.txt_ep_corpo.config(state="disabled")
        self._atualizar_url_endpoint()

    def _coletar_params_endpoint(self, spec: ep.EspecificacaoEndpoint) -> dict[str, str]:
        p_nomes = spec.parametros_caminho
        params: dict[str, str] = {}
        if len(p_nomes) >= 1:
            params[p_nomes[0]] = self.var_ep_param1.get().strip()
        if len(p_nomes) >= 2:
            params[p_nomes[1]] = self.var_ep_param2.get().strip()
        return params

    def _atualizar_url_endpoint(self) -> None:
        spec = self._endpoint_atual
        if not spec:
            self.lbl_ep_url.config(text="")
            return
        try:
            cam = ep.montar_caminho_endpoint(spec, self._coletar_params_endpoint(spec), self.var_ep_query.get().strip())
            self.lbl_ep_url.config(text=f"{self.empresa.erp_url.rstrip('/')}{k.PREFIXO_REST}{cam}")
        except ValueError as e:
            self.lbl_ep_url.config(text=f"Parâmetro pendente: {e}")

    def _exibir_resultado_endpoint(self, res: ResultadoSimulacaoEndpoint | None) -> None:
        self.txt_ep_resp.config(state="normal")
        self.txt_ep_resp.delete("1.0", "end")
        if res is None:
            self.lbl_ep_resp_status.config(text="Resposta: ainda não executado.", foreground=CINZA_TXT)
            self.bt_ep_salvar_arq.state(["disabled"])
            self.txt_ep_resp.config(state="disabled")
            return

        ct = res.resposta.content_type or ("application/json" if res.resposta.json is not None else "texto")
        req_txt = f" · {res.request_id}" if res.request_id else ""
        if res.ok:
            self.lbl_ep_resp_status.config(
                text=f"✔ HTTP {res.resposta.status} · {res.latencia_ms} ms · {ct}{req_txt}",
                foreground=VERDE,
            )
        else:
            self.lbl_ep_resp_status.config(
                text=f"✖ HTTP {res.resposta.status} · {res.latencia_ms} ms · {res.erro.codigo if res.erro else 'ERRO'}{req_txt}",
                foreground=VERMELHO,
            )

        if res.spec.tipo_resposta == "pdf" and res.ok:
            self.txt_ep_resp.insert(
                "1.0",
                f"DANFE PDF recebido com sucesso ({len(res.resposta.conteudo_bytes)} bytes).\n"
                "Use o botão 'Salvar XML / DANFE…' no rodapé para gravar o arquivo .pdf no computador.",
            )
            self.bt_ep_salvar_arq.state(["!disabled"])
        elif res.spec.tipo_resposta == "xml" and res.ok:
            self.txt_ep_resp.insert("1.0", res.resposta.texto or res.resposta.conteudo_bytes.decode("utf-8", errors="replace"))
            self.bt_ep_salvar_arq.state(["!disabled"])
        else:
            self.bt_ep_salvar_arq.state(["disabled"])
            if res.erro and res.resposta.status == 403:
                bloco = [res.erro.mensagem]
                if res.erro.passos:
                    bloco.append("\nComo resolver:\n" + "\n".join(res.erro.passos))
                self.txt_ep_resp.insert("1.0", "\n".join(bloco))
            elif res.resposta.json is not None:
                self.txt_ep_resp.insert("1.0", json.dumps(res.resposta.json, ensure_ascii=False, indent=2))
            elif res.resposta.texto:
                self.txt_ep_resp.insert("1.0", res.resposta.texto)
            elif res.erro:
                self.txt_ep_resp.insert("1.0", res.erro.mensagem)
            else:
                self.txt_ep_resp.insert("1.0", f"(sem corpo · HTTP {res.resposta.status})")
        self.txt_ep_resp.config(state="disabled")

    def _executar_endpoint_selecionado(self) -> None:
        spec = self._endpoint_atual
        if not spec:
            return
        if spec.publico:
            chave = config.ler_chave(self.empresa.conector_id) or ""
            cli = ClienteApi(self.empresa.erp_url, self.empresa.conector_id, chave, modo_api=config.MODO_REST_V1)
        else:
            cli = self._cliente(exigir_rest=True)
            if not cli:
                return
        params = self._coletar_params_endpoint(spec)
        query = self.var_ep_query.get().strip()
        corpo: dict | None = None
        if spec.tem_corpo:
            bruto = self.txt_ep_corpo.get("1.0", "end").strip()
            if bruto:
                try:
                    corpo = json.loads(bruto)
                except ValueError as e:
                    messagebox.showwarning("JSON inválido", f"Corrija o corpo JSON antes de executar:\n{e}")
                    return

        def rodar() -> None:
            try:
                sim = SimuladorEndpoints(Banco(self.banco.caminho), cli, ao_erro_403=self._enfileirar_403)
                res = sim.executar(spec, params=params, query=query, corpo=corpo)
                self.fila.put(("endpoint_res", res))
                if res.ok:
                    self.fila.put(f"Endpoint {res.spec.metodo} {res.caminho_resolvido} → HTTP {res.resposta.status} ({res.latencia_ms} ms).")
                elif res.erro:
                    self.fila.put(("log_erro", f"Endpoint {res.spec.id}: {res.erro.mensagem}"))
            except (ErroRede, ErroModoApi, ValueError) as e:
                self.fila.put(("log_erro", str(e)))
        self._em_fundo(rodar)

    def _simular_todos_endpoints(self, somente_leitura: bool) -> None:
        if self.rodando:
            return
        cli = self._cliente(exigir_rest=True)
        if not cli:
            return
        if not somente_leitura:
            total_ep = len(ep.CATALOGO_ENDPOINTS_REST)
            ok = messagebox.askyesno(
                f"Simular todos (ciclo completo · {total_ep})",
                f"Esta bateria executará todos os {total_ep} endpoints ativos da API REST v1 do Macuxi ERP, "
                "criando registros fictícios temporários (prefixo SIM*) e inativando-os ao final.\n\nContinuar?",
            )
            if not ok:
                return
        self.rodando = True
        self.sim_ep = SimuladorEndpoints(Banco(self.banco.caminho), cli, ao_erro_403=self._enfileirar_403)

        def ao_prog(res: ResultadoSimulacaoEndpoint, idx: int, total: int) -> None:
            self.fila.put(("endpoint_prog", (res, idx, total)))

        def rodar() -> None:
            try:
                qtd_get = sum(1 for e in ep.CATALOGO_ENDPOINTS_REST if e.eh_leitura)
                modo_txt = f"Leitura ({qtd_get} GETs)" if somente_leitura else f"Ciclo completo ({len(ep.CATALOGO_ENDPOINTS_REST)} endpoints)"
                self.fila.put(f"Simulação em lote iniciada: {modo_txt}.")
                resumo = self.sim_ep.simular_todos(somente_leitura=somente_leitura, ao_progresso=ao_prog)
                self.fila.put(("endpoint_bateria", resumo))
                self.fila.put(
                    f"Bateria {modo_txt} concluída em {resumo['duracao_ms']} ms: "
                    f"{resumo['sucesso_2xx']} OK · {resumo['bloqueado_403']} bloqueado(s) 403 · "
                    f"{resumo['pre_condicao']} pré-condição · {resumo['erros']} erro(s)."
                )
            except (ErroRede, ErroModoApi, ValueError) as e:
                self.fila.put(("log_erro", str(e)))
            finally:
                self.rodando = False
        self._em_fundo(rodar)

    def _salvar_resposta_binaria_endpoint(self) -> None:
        if not self._endpoint_atual:
            return
        res = self._resultados_endpoints.get(self._endpoint_atual.id)
        if not res or not res.ok:
            return
        ext = ".pdf" if res.spec.tipo_resposta == "pdf" else ".xml"
        arq = filedialog.asksaveasfilename(
            title="Salvar resposta da NF-e",
            defaultextension=ext,
            filetypes=[("PDF DANFE", "*.pdf")] if ext == ".pdf" else [("XML NF-e", "*.xml")],
        )
        if not arq:
            return
        dados = res.resposta.conteudo_bytes or res.resposta.texto.encode("utf-8")
        Path(arq).write_bytes(dados)
        self._log(f"Arquivo salvo em {arq} ({len(dados)} bytes).")

    def _limpar_resultados_endpoints(self) -> None:
        self._resultados_endpoints.clear()
        self.lbl_ep_placar.config(
            text=f"OpenAPI 3.1.0 · {len({e.caminho for e in ep.CATALOGO_ENDPOINTS_REST})} caminhos · {len(ep.CATALOGO_ENDPOINTS_REST)} operações"
        )
        self._listar_endpoints()
        self._exibir_resultado_endpoint(None)

    def _registrar_resultado_ep_ui(self, res: ResultadoSimulacaoEndpoint) -> None:
        self._resultados_endpoints[res.spec.id] = res
        if res.spec.id in self.grade_ep.get_children():
            http_txt, tempo_txt, tag = self._formatar_status_ep(res)
            esc_txt = res.spec.escopo or ("público" if res.spec.publico else "autenticado")
            self.grade_ep.item(
                res.spec.id,
                values=(res.spec.metodo, res.spec.caminho_completo, esc_txt, http_txt, tempo_txt),
                tags=(tag,) if tag else (),
            )
        if self._endpoint_atual and self._endpoint_atual.id == res.spec.id:
            self._exibir_resultado_endpoint(res)

    # ------------------------------------------------------------------------------------------------------- Histórico
    def _montar_historico(self) -> None:
        f = self.aba_hist
        # Topo somente com filtros (zero presets)
        filtros = ttk.Frame(f)
        filtros.pack(fill="x", pady=(0, 6))
        ttk.Label(filtros, text="Operação:").pack(side="left")
        self.var_filtro_op = tk.StringVar(value=next(iter(FILTRO_OPERACAO.keys())))
        cb_op = ttk.Combobox(
            filtros,
            textvariable=self.var_filtro_op,
            values=list(FILTRO_OPERACAO.keys()),
            state="readonly",
            width=32,
        )
        cb_op.pack(side="left", padx=6)
        cb_op.bind("<<ComboboxSelected>>", lambda _e: self._listar_hist(mostrar_aviso_data=True))

        ttk.Label(filtros, text="De:").pack(side="left", padx=(8, 0))
        self.var_data_de = tk.StringVar()
        self.ent_data_de = ttk.Entry(filtros, textvariable=self.var_data_de, width=11)
        self.ent_data_de.pack(side="left", padx=(4, 6))
        self.ent_data_de.bind("<Return>", lambda _e: self._listar_hist(mostrar_aviso_data=True))

        ttk.Label(filtros, text="Até:").pack(side="left")
        self.var_data_ate = tk.StringVar()
        self.ent_data_ate = ttk.Entry(filtros, textvariable=self.var_data_ate, width=11)
        self.ent_data_ate.pack(side="left", padx=(4, 6))
        self.ent_data_ate.bind("<Return>", lambda _e: self._listar_hist(mostrar_aviso_data=True))

        ttk.Label(filtros, text="(DD/MM/AAAA)", foreground=CINZA_TXT).pack(side="left", padx=(0, 8))

        ttk.Label(filtros, text="Buscar:").pack(side="left")
        self.var_busca_hist = tk.StringVar()
        ent_bh = ttk.Entry(filtros, textvariable=self.var_busca_hist, width=22)
        ent_bh.pack(side="left", padx=6, fill="x", expand=True)
        ent_bh.bind("<Return>", lambda _e: self._listar_hist(mostrar_aviso_data=True))

        # Grade principal
        wrap_h = ttk.Frame(f)
        wrap_h.pack(fill="both", expand=True)
        cols = ["em", "operacao", "cadastro", "recurso_rest", "lote_id", "http_status", "status", "recebidas", "novas", "atualizadas", "com_erro"]
        rotulos = {
            "em": "Data e hora", "operacao": "Operação", "cadastro": "Cadastro / Recurso",
            "recurso_rest": "Endpoint REST", "lote_id": "Lote / ID", "http_status": "HTTP",
            "status": "Situação", "recebidas": "Qtd", "novas": "Novas", "atualizadas": "Atualiz.", "com_erro": "Erros",
        }
        larguras = {
            "em": 140, "operacao": 115, "cadastro": 135, "recurso_rest": 225,
            "lote_id": 110, "http_status": 52, "status": 150, "recebidas": 55, "novas": 55, "atualizadas": 60, "com_erro": 52,
        }
        self.hist = ttk.Treeview(wrap_h, columns=cols, show="headings", selectmode="browse")
        for c in cols:
            self.hist.heading(c, text=rotulos[c])
            self.hist.column(c, width=larguras[c], stretch=(c == "recurso_rest"))
        self.hist.tag_configure("erro", foreground=VERMELHO)
        self.hist.tag_configure("alerta", foreground=AMBAR)
        self.hist.tag_configure("ok", foreground=VERDE)
        sy = ttk.Scrollbar(wrap_h, orient="vertical", command=self.hist.yview)
        sx = ttk.Scrollbar(wrap_h, orient="horizontal", command=self.hist.xview)
        self.hist.configure(yscrollcommand=sy.set, xscrollcommand=sx.set)
        self.hist.grid(row=0, column=0, sticky="nsew")
        sy.grid(row=0, column=1, sticky="ns")
        sx.grid(row=1, column=0, sticky="ew")
        wrap_h.rowconfigure(0, weight=1)
        wrap_h.columnconfigure(0, weight=1)
        self.hist.bind("<Double-1>", self._ver_erros)
        self.hist.bind("<<TreeviewSelect>>", lambda _e: self._atualizar_detalhe_hist())

        # Painel inferior de detalhes / erros por linha
        q_det = ttk.LabelFrame(f, text="Detalhes / erros por linha do item selecionado (sem valores/PII)", padding=6)
        q_det.pack(fill="x", pady=(6, 6))
        self.lbl_hist_detalhe = ttk.Label(q_det, text="Selecione um item do histórico para ver detalhes.", foreground=CINZA_TXT)
        self.lbl_hist_detalhe.pack(anchor="w", pady=(0, 4))
        self.grade_erros = ttk.Treeview(
            q_det, columns=("external_id", "campo", "codigo", "mensagem"), show="headings", height=4
        )
        for col, tit, larg in [
            ("external_id", "external_id", 150),
            ("campo", "campo", 140),
            ("codigo", "codigo", 150),
            ("mensagem", "mensagem (ERP)", 460),
        ]:
            self.grade_erros.heading(col, text=tit)
            self.grade_erros.column(col, width=larg, stretch=(col == "mensagem"))
        self.grade_erros.pack(fill="x")

        # Barra única no rodapé (botões sempre embaixo e juntos)
        rodape = ttk.Frame(f)
        rodape.pack(fill="x")
        ttk.Button(rodape, text="Atualizar histórico", command=lambda: self._listar_hist(mostrar_aviso_data=True)).pack(side="left")
        self.bt_exportar_hist_txt = ttk.Button(rodape, text="Exportar TXT", command=self._exportar_historico_txt)
        self.bt_exportar_hist_txt.pack(side="left", padx=6)
        ttk.Button(rodape, text="Ver detalhes / erros", command=lambda: self._ver_erros(None)).pack(side="left")
        self.bt_confirmar_inativacao = ttk.Button(
            rodape, text="Confirmar inativação (trava 30%)", command=self._confirmar_inativacao
        )
        self.bt_confirmar_inativacao.pack(side="left", padx=6)
        self.bt_confirmar_inativacao.state(["disabled"])
        ttk.Button(rodape, text="Limpar filtros", command=self._limpar_filtros_hist).pack(side="right")

        self._listar_hist()

    def _limpar_filtros_hist(self) -> None:
        self.var_filtro_op.set(next(iter(FILTRO_OPERACAO.keys())))
        if hasattr(self, "var_data_de"):
            self.var_data_de.set("")
        if hasattr(self, "var_data_ate"):
            self.var_data_ate.set("")
        self.var_busca_hist.set("")
        self._listar_hist()

    def _ler_intervalo_datas_hist(self, mostrar_aviso: bool = False) -> tuple[bool, object | None, object | None]:
        de_txt = self.var_data_de.get().strip() if hasattr(self, "var_data_de") else ""
        ate_txt = self.var_data_ate.get().strip() if hasattr(self, "var_data_ate") else ""
        try:
            de_dt = parsear_data_filtro(de_txt)
            ate_dt = parsear_data_filtro(ate_txt)
        except ValueError as exc:
            if mostrar_aviso:
                messagebox.showwarning("Filtro de data", str(exc))
            return False, None, None
        if de_dt and ate_dt and de_dt > ate_dt:
            if mostrar_aviso:
                messagebox.showwarning("Filtro de data", "A data inicial ('De') não pode ser maior que a data final ('Até').")
            return False, None, None
        return True, de_dt, ate_dt

    def _listar_hist(self, mostrar_aviso_data: bool = False) -> bool:
        ok_datas, de_dt, ate_dt = self._ler_intervalo_datas_hist(mostrar_aviso=mostrar_aviso_data)
        if not ok_datas:
            return False
        op_filtro = FILTRO_OPERACAO.get(self.var_filtro_op.get(), "todas") if hasattr(self, "var_filtro_op") else "todas"
        busca = self.var_busca_hist.get().strip() if hasattr(self, "var_busca_hist") else ""
        self._historico_atual = self.banco.historico(
            limite=1000,
            operacao=op_filtro,
            filtro=busca,
            data_de=de_dt,
            data_ate=ate_dt,
        )
        self.hist.delete(*self.hist.get_children())
        for i, h in enumerate(self._historico_atual):
            op_cod = h.get("operacao") or "lote"
            op_rot = ROTULO_OPERACAO.get(op_cod, op_cod)
            cad_key = h.get("cadastro") or ""
            cad_rot = k.ROTULOS.get(cad_key, k.ROTULOS_RECURSOS_REST.get(cad_key, cad_key))
            status = str(h.get("status") or "")
            http_st = h.get("http_status")
            tag = ""
            if status.startswith("pre_condicao") or status in ("concluido_com_erros", "aguardando_confirmacao"):
                tag = "alerta"
            elif (http_st and int(http_st) >= 400) or status in ("falhou", "consulta_recusada", "escopo_insuficiente", "modulo_inativo", "empresa_inativa"):
                tag = "erro"
            elif status in ("ok", "concluido", "criado", "atualizado", "recebido", "inativado (lógico)", "inativacao_confirmada"):
                tag = "ok"
            valores = [
                k.data_hora_local(h.get("em") or ""),
                op_rot,
                cad_rot,
                h.get("recurso_rest") or "",
                (h.get("lote_id") or "")[:16],
                "" if http_st is None else str(http_st),
                status,
                "" if h.get("recebidas") is None else str(h.get("recebidas")),
                "" if h.get("novas") is None else str(h.get("novas")),
                "" if h.get("atualizadas") is None else str(h.get("atualizadas")),
                "" if h.get("com_erro") is None else str(h.get("com_erro")),
            ]
            self.hist.insert("", "end", iid=str(i), values=valores, tags=(tag,) if tag else ())
        self._atualizar_detalhe_hist()
        return True

    def _exportar_historico_txt(self) -> None:
        if not self._listar_hist(mostrar_aviso_data=True):
            return
        if not self._historico_atual:
            messagebox.showinfo("Exportar TXT", "Não há registros no histórico com os filtros atuais para exportar.")
            return
        data_hoje = datetime.now().strftime("%Y-%m-%d")
        arq = filedialog.asksaveasfilename(
            title="Exportar histórico para TXT",
            defaultextension=".txt",
            filetypes=[("Arquivo de texto", "*.txt")],
            initialfile=f"historico-simulador-{data_hoje}.txt",
        )
        if not arq:
            return
        segredos: list[str] = []
        chave_atual = self.var_chave.get().strip() if hasattr(self, "var_chave") else ""
        if chave_atual:
            segredos.append(chave_atual)
        chave_salva = config.ler_chave(self.empresa.conector_id) or ""
        if chave_salva:
            segredos.append(chave_salva)
        conteudo = formatar_historico_txt(
            self._historico_atual,
            versao_simulador=VERSAO_SIMULADOR,
            filtro_operacao=self.var_filtro_op.get() if hasattr(self, "var_filtro_op") else "Todas",
            filtro_data_de=self.var_data_de.get().strip() if hasattr(self, "var_data_de") else "",
            filtro_data_ate=self.var_data_ate.get().strip() if hasattr(self, "var_data_ate") else "",
            filtro_busca=self.var_busca_hist.get().strip() if hasattr(self, "var_busca_hist") else "",
            obter_erros_linha=self.banco.erros,
            rotulos_operacao=ROTULO_OPERACAO,
            rotulos_cadastro={**k.ROTULOS_RECURSOS_REST, **k.ROTULOS},
            chaves_sensiveis=segredos,
        )
        Path(arq).write_text(conteudo, encoding="utf-8")
        self._log(f"Histórico exportado ({len(self._historico_atual)} registro(s)) para {Path(arq).name}.")
        messagebox.showinfo("Exportar TXT", f"{len(self._historico_atual)} registro(s) exportado(s) para:\n{arq}")

    def _item_hist_selecionado(self) -> dict | None:
        sel = self.hist.selection()
        if not sel:
            return None
        idx = int(sel[0])
        return self._historico_atual[idx] if 0 <= idx < len(self._historico_atual) else None

    def _atualizar_detalhe_hist(self) -> None:
        if not hasattr(self, "grade_erros"):
            return
        self.grade_erros.delete(*self.grade_erros.get_children())
        item = self._item_hist_selecionado()
        if not item:
            self.lbl_hist_detalhe.config(text="Selecione um item do histórico para ver detalhes.")
            self.bt_confirmar_inativacao.state(["disabled"])
            return
        status = str(item.get("status") or "")
        self.bt_confirmar_inativacao.state(["!disabled"] if status == "aguardando_confirmacao" else ["disabled"])
        op_rot = ROTULO_OPERACAO.get(item.get("operacao") or "lote", item.get("operacao") or "lote")
        cad_key = item.get("cadastro") or ""
        cad_rot = k.ROTULOS.get(cad_key, k.ROTULOS_RECURSOS_REST.get(cad_key, cad_key))
        detalhe = item.get("detalhe") or ""
        resumo = f"{op_rot} · {cad_rot} · {item.get('recurso_rest') or '-'} · situação: {status}"
        if detalhe:
            resumo += f" · {detalhe}"
        self.lbl_hist_detalhe.config(text=resumo[:220])
        lote_id = item.get("lote_id") or ""
        if lote_id:
            for e in self.banco.erros(lote_id)[:100]:
                self.grade_erros.insert(
                    "", "end",
                    values=(e.get("external_id") or "", e.get("campo") or "", e.get("codigo") or "", e.get("mensagem") or ""),
                )

    def _ver_erros(self, _e) -> None:
        item = self._item_hist_selecionado()
        if not item:
            return
        lote = item.get("lote_id") or ""
        erros = self.banco.erros(lote) if lote else []
        if erros:
            txt = "\n".join(f"{e['external_id']} · {e['campo']} · {e['codigo']} · {e['mensagem']}" for e in erros[:100])
        else:
            txt = item.get("detalhe") or "Sem erros por linha."
        messagebox.showinfo(f"Detalhes · {lote[:12] or item.get('status')}", txt)

    def _confirmar_inativacao(self) -> None:
        item = self._item_hist_selecionado()
        if not item or item.get("status") != "aguardando_confirmacao":
            return
        lote_id = str(item.get("lote_id") or "")
        cadastro = str(item.get("cadastro") or "")
        token = simpledialog.askstring(
            "Confirmar inativação (trava 30%)",
            f"Lote {lote_id[:12]} em aguardando_confirmacao.\nInforme o token X-Macuxi-Confirmar-Inativacao emitido pelo ERP:",
            show="•",
        )
        if not token or not token.strip():
            return
        cli = self._cliente(exigir_rest=True)
        if not cli:
            return

        def rodar() -> None:
            try:
                sinc = Sincronizador(Banco(self.banco.caminho), cli, aviso=self.fila.put, ao_erro_403=self._enfileirar_403)
                sinc.confirmar_inativacao_lote(lote_id, cadastro, token.strip())
            except (ErroRede, ErroModoApi) as e:
                self.fila.put(("log_erro", str(e)))
        self._em_fundo(rodar)

    # ------------------------------------------------------------------------------------------------------- log
    def _log(self, msg: str, erro: bool = False) -> None:
        self.txt.config(state="normal")
        linha = f"{datetime.now():%d/%m %H:%M:%S}  {msg}\n"
        if erro:
            self.txt.insert("end", linha, ("erro",))
        else:
            self.txt.insert("end", linha)
        self.txt.see("end")
        self.txt.config(state="disabled")
        self.lbl_estado.config(text=f"Estado: {msg[:140]}")

    def _ler_fila(self) -> None:
        mudou_hist = False
        mudou_receb = False
        while not self.fila.empty():
            evento = self.fila.get()
            if isinstance(evento, tuple) and len(evento) == 2:
                tipo, dado = evento
                if tipo == "log_erro":
                    self._log(str(dado), erro=True)
                    mudou_hist = True
                elif tipo == "erro_403" and isinstance(dado, ErroAmigavel):
                    self._mostrar_erro_403(dado)
                    mudou_hist = True
                elif tipo == "permissoes" and isinstance(dado, dict):
                    self._atualizar_quadro_permissoes(dado)
                elif tipo == "recebidos":
                    mudou_hist = True
                    mudou_receb = True
                elif tipo == "endpoint_res" and isinstance(dado, ResultadoSimulacaoEndpoint):
                    self._registrar_resultado_ep_ui(dado)
                    mudou_hist = True
                elif tipo == "endpoint_prog" and isinstance(dado, tuple) and len(dado) == 3:
                    res_p, idx_p, tot_p = dado
                    if isinstance(res_p, ResultadoSimulacaoEndpoint):
                        self._registrar_resultado_ep_ui(res_p)
                        self.lbl_ep_placar.config(text=f"Executando simulação: {idx_p}/{tot_p} endpoints…")
                elif tipo == "endpoint_bateria" and isinstance(dado, dict):
                    self.lbl_ep_placar.config(
                        text=f"Bateria ({dado['total']}/{dado['esperado']}): "
                             f"{dado['sucesso_2xx']} OK · {dado['bloqueado_403']} 403 · "
                             f"{dado['pre_condicao']} pré-cond · {dado['erros']} erro(s)"
                    )
                    mudou_hist = True
                else:
                    self._log(str(dado))
                    mudou_hist = True
            else:
                self._log(str(evento))
                mudou_hist = True
        if mudou_hist:
            self._listar_hist()
        if mudou_receb:
            self._atualizar_contadores_recebidos()
            if self.var_grupo.get() != "locais":
                self._listar()
        self.after(300, self._ler_fila)


def main() -> None:
    App().mainloop()


if __name__ == "__main__":
    main()
