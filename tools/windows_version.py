"""Build English Windows version metadata while keeping the public EXE filename stable."""
import re
from PyInstaller.utils.win32.versioninfo import (VSVersionInfo, FixedFileInfo, StringFileInfo,
    StringTable, StringStruct, VarFileInfo, VarStruct)


def version_info(name,version,suffix=''):
    """Embed the canonical product name and preview version without renaming profile identities."""
    numbers=tuple(map(int,version.split('-',1)[0].split('.')))
    match=re.search(r'\.([0-9]+)$',version)
    numeric=(*numbers,int(match.group(1)) if match else 0)
    return VSVersionInfo(ffi=FixedFileInfo(filevers=numeric,prodvers=numeric,mask=0x3f,
        flags=2,OS=0x40004,fileType=1,subtype=0,date=(0,0)),kids=[
        StringFileInfo([StringTable('040904B0',[
            StringStruct('FileDescription',name),StringStruct('ProductName',name),
            StringStruct('InternalName',name+suffix),StringStruct('OriginalFilename',name+suffix+'.exe'),
            StringStruct('FileVersion',version),StringStruct('ProductVersion',version)])]),
        VarFileInfo([VarStruct('Translation',[1033,1200])])])
