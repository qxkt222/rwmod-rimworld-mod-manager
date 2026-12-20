# -*- mode: python ; coding: utf-8 -*-

from PyInstaller.building.datastruct import Tree


a = Analysis(
    ['src\\rwmod\\cli.py'],
    pathex=['src'],
    binaries=[],
    datas=[
        ('static', 'static'),
        ('parallel-downloader/THIRD-PARTY-NOTICES.txt', 'parallel-downloader'),
    ],
    hiddenimports=[
        # Web UI (started via `rwmod web` → uvicorn.run("rwmod.server:app")).
        # uvicorn.run() takes a *string*, so modulegraph can't follow the
        # import chain — every module used by the web app must be listed here.
        'rwmod.server',
        'uvicorn',
        'uvicorn.loops.auto',
        'uvicorn.loops.asyncio',
        'uvicorn.protocols.http.auto',
        'uvicorn.protocols.http.h11_impl',
        'uvicorn.protocols.websockets.auto',
        'uvicorn.protocols.websockets.wsproto_impl',
        'uvicorn.lifespan.on',
        'uvicorn.lifespan.off',
        # Core modules
        'rwmod.autoupdate',
        'rwmod.backup',
        'rwmod.cache_db',
        'rwmod.config',
        'rwmod.database',
        'rwmod.deps',
        'rwmod.download',
        'rwmod.download.core',
        'rwmod.download.deps',
        'rwmod.download.install',
        'rwmod.download.locks',
        'rwmod.download.outcomes',
        'rwmod.download.parallel_downloader',
        'rwmod.downloader',
        'rwmod.errors',
        'rwmod.i18n',
        'rwmod.load_order',
        'rwmod.logger',
        'rwmod.metadata',
        'rwmod.mod_conflicts',
        'rwmod.mod_cache',
        'rwmod.models',
        'rwmod.models.schemas',
        'rwmod.offline',
        'rwmod.parser',
        'rwmod.profile',
        'rwmod.queue',
        'rwmod.rimpy_db',
        'rwmod.rimsort',
        'rwmod.save_health',
        'rwmod.save_parser',
        'rwmod.skymods',
        'rwmod.steamcmd',
        'rwmod.tags',
        'rwmod.transfer',
        'rwmod.undo',
        'rwmod.utils',
        'rwmod.version_support',
        'rwmod.workshop',
        'rwmod.workshop_cache',
        # All router modules
        'rwmod.routers.auto_update',
        'rwmod.routers.backups',
        'rwmod.routers.cache',
        'rwmod.routers.compat',
        'rwmod.routers.config',
        'rwmod.routers.conflicts',
        'rwmod.routers.dashboard',
        'rwmod.routers.download',
        'rwmod.routers.health',
        'rwmod.routers.history',
        'rwmod.routers.metrics',
        'rwmod.routers.mods',
        'rwmod.routers.profiles',
        'rwmod.routers.queue',
        'rwmod.routers.rimsort',
        'rwmod.routers.saves',
        'rwmod.routers.tags',
        'rwmod.routers.transfer',
        'rwmod.routers.undo',
        'rwmod.routers.workshop',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        # Hard-fail-safe: never pull in unrelated heavy AI/data packages even if
        # a build is accidentally run against a global Python that has them.
        # rwmod only needs fastapi/pydantic/typer/uvicorn.
        'torch',
        'torchvision',
        'cv2',
        'polars',
        'numpy',
        'scipy',
        'pandas',
        'sklearn',
        'scikit_learn',
        'tensorflow',
        'keras',
        'transformers',
        'sentence_transformers',
        'datasets',
        'accelerate',
        'tokenizers',
        'matplotlib',
        'PIL',
        'bokeh',
        'plotly',
        'seaborn',
        'nltk',
        'spacy',
        'openai',
        'anthropic',
        'paddle',
        'paddleocr',
        'colossalai',
        'tkinter',
        'IPython',
        'jupyter',
        'notebook',
        'nbformat',
        'nbdime',
        'mpl_toolkits',
    ],
    noarchive=False,
    optimize=0,
)
# Bundle the steamcmd *program* only — exclude the steamapps/ download cache
# (downloaded mods, user data), userdata/, and other runtime caches/logs to
# keep the EXE small. Excluded: steamapps (downloaded mods), userdata,
# depotcache (download manifests), appcache (Steam cache), logs, siteserverui
# (unrelated Steam site-server UI), package (the ~30 MB self-update zips — the
# SteamCMD client re-downloads them on first run), *.old backups and
# update_hosts_cached.vdf.
#
# Tree.excludes is NOT a glob matcher: PyInstaller compares each name against
# the exact basename, and only a leading `*` is special — `*.ext` matches that
# extension. The previous entry `steamcmd_siteserverui_win64.zip*` therefore
# matched nothing (the real files are `...zip.vz.<hash>_<size>` in package/).
# Exclude the whole `package` directory instead; that removes those archives
# and the rest of the self-update cache in one rule.
a.datas += Tree(
    'steamcmd',
    prefix='steamcmd',
    excludes=[
        'steamapps',
        'userdata',
        'depotcache',
        'appcache',
        'logs',
        'siteserverui',
        'package',
        '*.old',
        'update_hosts_cached.vdf',
    ],
)

# Bundle the C# parallel-downloader publish output (directory form: exe + dlls
# + self-contained runtime + SteamKit2.dll) into MEIPASS/parallel-downloader/.
# parallel_downloader.resolve_exe_path() looks for exactly
# bundle_root()/parallel-downloader/rwmod-parallel.exe, so the Tree prefix is
# 'parallel-downloader' (NOT 'parallel-downloader/dist').
# Windows needs the executable bit set on the apphost and native DLLs after
# extraction; PyInstaller preserves file mode from the source tree, and the
# publish output has .exe/.dll (the PE format itself doesn't rely on POSIX
# exec bits). THIRD-PARTY-NOTICES.txt ships alongside via `datas` above.
a.datas += Tree('parallel-downloader/dist', prefix='parallel-downloader')

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='rwmod',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
