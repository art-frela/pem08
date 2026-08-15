"""
Скрипт сборки десктопного приложения: Windows -> .exe, macOS -> .app
"""
import os
import sys
import subprocess
import shutil
from pathlib import Path


def build_exe():
    """Собрать приложение (.exe на Windows, .app на macOS)"""
    print("=" * 60)
    print("🔨 СБОРКА DESKTOP ПРИЛОЖЕНИЯ")
    print("=" * 60)
    
    # Текущая директория
    current_dir = Path(__file__).parent
    
    # Проверяем наличие PyInstaller
    print("\n📦 Проверка PyInstaller...")
    try:
        import PyInstaller
        print(f"   ✓ PyInstaller {PyInstaller.__version__}")
    except ImportError:
        print("   ✗ PyInstaller не установлен")
        print("   Установка: pip install pyinstaller")
        sys.exit(1)
    
    # Имя приложения
    app_name = "CompetitorMonitor"
    
    is_windows = sys.platform.startswith("win")
    is_macos = sys.platform == "darwin"
    
    # Параметры PyInstaller
    pyinstaller_args = [
        "pyinstaller",
        "--name", app_name,
        "--windowed",          # Без консоли
        "--noconfirm",         # Перезаписывать без подтверждения
        "--clean",             # Очистить кеш
        
        # Иконка (если есть)
        # "--icon", "icon.ico",
        
        # Добавляем файлы
        "--add-data", f"styles.py{os.pathsep}.",
        "--add-data", f"api_client.py{os.pathsep}.",
        "--add-data", f"config_store.py{os.pathsep}.",
        
        # Скрытые импорты
        "--hidden-import", "PyQt6",
        "--hidden-import", "PyQt6.QtCore",
        "--hidden-import", "PyQt6.QtWidgets",
        "--hidden-import", "PyQt6.QtGui",
        "--hidden-import", "requests",
        
        # Главный файл
        "main.py"
    ]
    
    if is_macos:
        # macOS: .app-бандл не может быть single-file — onefile + windowed
        # deprecated в PyInstaller 6 и станет ошибкой в 7.0
        pyinstaller_args.append("--onedir")
        artifact_path = current_dir / "dist" / f"{app_name}.app"
        artifact_label = f"{app_name}.app"
    else:
        # Windows: один .exe файл (на прочих платформах — единый бинарь)
        pyinstaller_args.append("--onefile")
        artifact_path = current_dir / "dist" / (f"{app_name}.exe" if is_windows else app_name)
        artifact_label = artifact_path.name
    
    print(f"\n🚀 Запуск сборки: {artifact_label}")
    print("-" * 60)
    
    # Запускаем PyInstaller
    result = subprocess.run(pyinstaller_args, cwd=current_dir)
    
    if result.returncode != 0:
        print("\n❌ Ошибка сборки")
        sys.exit(1)
    
    if not artifact_path.exists():
        print(f"\n❌ Ошибка: {artifact_label} не найден")
        sys.exit(1)
    
    if is_macos:
        # Размер .app-бандла = сумма всех файлов внутри
        size_bytes = sum(f.stat().st_size for f in artifact_path.rglob("*") if f.is_file())
    else:
        size_bytes = artifact_path.stat().st_size
    size_mb = size_bytes / (1024 * 1024)
    
    print("\n" + "=" * 60)
    print("✅ СБОРКА ЗАВЕРШЕНА УСПЕШНО!")
    print("=" * 60)
    print(f"\n📁 Файл: {artifact_path}")
    print(f"📊 Размер: {size_mb:.1f} MB")
    print("\n💡 Для запуска:")
    print("   1. Запустите backend: python run.py")
    if is_macos:
        print(f"   2. open {artifact_path}")
    elif is_windows:
        print(f"   2. Запустите {app_name}.exe")
    else:
        print(f"   2. Запустите ./{app_name}")


def clean():
    """Очистить артефакты сборки"""
    current_dir = Path(__file__).parent
    
    dirs_to_remove = ["build", "dist", "__pycache__"]
    files_to_remove = ["*.spec"]
    
    print("🧹 Очистка артефактов сборки...")
    
    for dir_name in dirs_to_remove:
        dir_path = current_dir / dir_name
        if dir_path.exists():
            shutil.rmtree(dir_path)
            print(f"   Удалено: {dir_name}/")
    
    for pattern in files_to_remove:
        for file in current_dir.glob(pattern):
            file.unlink()
            print(f"   Удалено: {file.name}")
    
    print("✓ Очистка завершена")


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "clean":
        clean()
    else:
        build_exe()

