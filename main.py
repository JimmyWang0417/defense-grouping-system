import flet as ft

from defense_grouping.client.main import main

if __name__ == "__main__":
    ft.run(main, assets_dir="src/assets", no_cdn=True)
