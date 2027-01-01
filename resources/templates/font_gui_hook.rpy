# 由 renpy-translate 生成：翻译语言 GUI 字体 Hook
# 通过拦截字体加载入口按当前语言映射字体，不修改游戏原始脚本。
init python early hide:
    import renpy

    if "tl_font_dic" not in globals():
        tl_font_dic = {}
        _rat_saved_load_face = renpy.text.font.load_face

        def _rat_patched_load_face(fn, *args, **kwargs):
            mapping = tl_font_dic.get(renpy.game.preferences.language)
            if mapping is not None:
                fn = mapping[0]
                renpy.config.rtl = bool(mapping[1])
            return _rat_saved_load_face(fn, *args, **kwargs)

        renpy.text.font.load_face = _rat_patched_load_face

    tl_font_dic["{tl_name}"] = ("fonts/{font_name}", False)

    _rat_saved_reload_all = renpy.reload_all

    def _rat_patched_reload_all():
        renpy.text.font.free_memory()
        renpy.text.font.load_face = _rat_saved_load_face
        try:
            return _rat_saved_reload_all()
        finally:
            renpy.reload_all = _rat_saved_reload_all

    renpy.reload_all = _rat_patched_reload_all
