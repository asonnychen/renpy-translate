translate {tl_name} python:
    # 对话正文使用思源黑体粗体
    gui.text_font = "tl/{tl_name}/fonts/SourceHanSansCN-Bold.ttf"
    # 角色名使用圆体
    gui.name_text_font = "tl/{tl_name}/fonts/KNMaiyuan-Regular.ttf"
    # 设置界面使用 MiSans 粗体
    gui.interface_text_font = "tl/{tl_name}/fonts/MiSans-Bold.ttf"
    # 按钮沿用界面字体
    gui.button_text_font = gui.interface_text_font
    # 选项沿用对话字体
    gui.choice_button_text_font = gui.text_font
    # 系统提示使用 MiSans 常规
    gui.system_font = "tl/{tl_name}/fonts/MiSans-Regular.ttf"
