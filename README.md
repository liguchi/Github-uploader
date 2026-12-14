# GitHub Uploader (wxPython accesible)

Cliente de escritorio en Python y wxPython para publicar archivos y carpetas en repositorios de GitHub usando una cuenta existente, diseñado para ser totalmente compatible con lectores de pantalla en Windows (NVDA, JAWS y Narrador).

## Características

- **Uso de cuenta existente**:
  - Detección automática desde el Administrador de credenciales de Windows, Git Credential Manager (`git credential fill`), GitHub CLI (`gh auth token`) o variables de entorno (`GITHUB_TOKEN` / `GH_TOKEN`).
  - Inicio de sesión interactivo mediante Git Credential Manager (navegador).
  - Conexión mediante Token de acceso personal (PAT) con almacenamiento cifrado en el Administrador de credenciales de Windows.
- **Publicación en GitHub**:
  - Selección de repositorios existentes (propios, de organizaciones o colaborador) o ingreso manual `usuario/repositorio`.
  - Creación de nuevos repositorios directamente desde la aplicación.
  - Selección de rama existente o creación automática de una rama nueva al publicar.
  - Cola de archivos individuales o carpetas completas (conservando su estructura de subcarpetas), edición de rutas destino (`F2`), carpeta base opcional y envío en un único commit atómico (con soporte automático para repositorios vacíos).
- **Accesibilidad para lectores de pantalla**:
  - Controles nativos Win32/wxPython con orden lógico de tabulación y etiquetas asociadas.
  - Nombres accesibles explícitos (`SetName`), atajos con `Alt+letra` y aceleradores de teclado (`Ctrl+O`, `Ctrl+Shift+O`, `Ctrl+L`, `Ctrl+R`, `Ctrl+N`, `Ctrl+Enter`/`F5`, `F1`).
  - Anuncios en vivo mediante Windows UI Automation (`UiaRaiseNotificationEvent`) sin robar el foco durante la subida.

## Ejecución

### Ejecutable portátil (sin instalación)

Puedes ejecutar directamente:

```text
dist\GitHubUploader.exe
```

### Desde código fuente

```powershell
python main.py
```

### Recompilar el ejecutable

```powershell
python -m PyInstaller --noconfirm --clean GitHubUploader.spec
```

## Pruebas

```powershell
python -m unittest discover -s tests -v
```
