import os
import sys

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, RAIZ)
# Las pruebas de este proceso son del perfil MAU, el de siempre. Las de otro perfil corren en
# un proceso aparte (el perfil se fija al importar app.perfil y no se puede cambiar despues).
os.environ.pop("PERFIL", None)
