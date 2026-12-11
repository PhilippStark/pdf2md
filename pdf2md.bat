@echo off
REM Double-click or drag a folder onto this file to convert all PDFs in it.
REM Usage from a terminal:  pdf2md.bat "C:\path\to\LitPDFs" [options]
call conda activate pdf2md 2>nul
python "%~dp0pdf2md.py" %*
if "%~1"=="" (echo Usage: pdf2md.bat FOLDER_OR_PDF [options]) 
pause
