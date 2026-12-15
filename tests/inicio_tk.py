"""Inicialização do interpretador gráfico nas provas do Windows."""
import re
import time
import warnings
from pathlib import Path


def criador_windows(criar, tcl, tk):
    """Só repete a leitura transitória de um script já conferido na cópia local."""
    from tkinter import TclError

    def iniciar(*args, **kwargs):
        for tentativa in range(3):
            try:
                return criar(*args, **kwargs)
            except TclError as erro:
                texto = str(erro)
                if tentativa == 2 or not texto.startswith(("Can't find a usable init.tcl", "Can't find a usable tk.tcl")):
                    raise
                falha = re.search(r'couldn\'t read file "([^"]+\.tcl)": (?:No error|no such file or directory)$',
                                  texto, re.MULTILINE)
                if not falha:
                    raise
                arquivo = Path(falha[1]).resolve()
                if not (arquivo.is_relative_to(tcl) or arquivo.is_relative_to(tk)) or not arquivo.is_file():
                    raise
                warnings.warn(f"Leitura intermitente de {arquivo.name} ao iniciar Tcl/Tk. "
                              f"Nova tentativa {tentativa + 1} de 2.", RuntimeWarning, stacklevel=2)
                time.sleep((0.05, 0.2)[tentativa])

    return iniciar
