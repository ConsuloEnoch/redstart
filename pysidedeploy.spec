[app]
title = ShiliaoKB
project_dir = .
input_file = shiliao_kb\app.py
exec_directory = packaging/out/core
project_file = 
icon =

[python]
python_path =
packages = Nuitka==4.1.1
android_packages = buildozer==1.5.0,cython==0.29.33

[qt]
qml_files = 
excluded_qml_plugins = 
modules = Core,Gui,Widgets
plugins = iconengines,imageformats,platforminputcontexts,platforms,styles

[android]
wheel_pyside = 
wheel_shiboken = 
plugins = 

[nuitka]
macos.permissions = 
mode = standalone
extra_args = --quiet --assume-yes-for-downloads --noinclude-qt-translations --include-package=src --include-package=gui --include-package=migrations --include-data-dir=gui/assets=gui/assets --include-data-dir=migrations=migrations --nofollow-import-to=paddle --nofollow-import-to=paddleocr --nofollow-import-to=paddlex

[buildozer]
mode = debug
recipe_dir = 
jars_dir = 
ndk_path = 
sdk_path = 
local_libs = 
arch = 

