# NCU RT4 simple spectrum viewer 
## Overview
This is very basic and simplistic spectrum viewer for Nicolaus Copernicus university 32-meter radio telescope. It utilizes browser window to display data, loaded from .fits file.

## Requirements
- gfortran - FITSIO requires it for building
- linux operating system (does not work under windows due to FITSIO build requirements)
- web browser
- python 3.11 or newer

## How to install?
### Via [UV](https://docs.astral.sh/uv/)...
in repository main directory
```bash
uv sync
uv tool install .
```
### ... or via PIP
```bash
python3 -m pip install .
```

## Usage
Write anywhere in the terminal window

```bash
rt4fv fits_file.fits
```
or 
```bash
rt4fv
```

in both cases, browser window with UI will open:

![UI of the app](img/ui_web.png)