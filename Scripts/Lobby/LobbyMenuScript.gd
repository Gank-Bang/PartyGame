extends Control

## Intervalle de rafraîchissement automatique de la liste des parties ouvertes (s).
const _REFRESH_INTERVAL: float = 3.0

@onready var name_input:  LineEdit      = $Panel/Margin/VBox/NameInput
@onready var host_btn:    Control       = $Panel/Margin/VBox/BtnRow/HostBtn
@onready var join_btn:    Control       = $Panel/Margin/VBox/BtnRow/JoinBtn
@onready var code_only_check: CheckBox  = $Panel/Margin/VBox/CodeOnlyCheck
@onready var join_panel:  VBoxContainer = $Panel/Margin/VBox/JoinPanel
@onready var code_input:  LineEdit      = $Panel/Margin/VBox/JoinPanel/CodeInput
@onready var confirm_btn: Control       = $Panel/Margin/VBox/JoinPanel/ConfirmBtn
@onready var refresh_btn: Button        = $Panel/Margin/VBox/OpenGamesHeader/RefreshBtn
@onready var games_list:  VBoxContainer = $Panel/Margin/VBox/OpenGamesBox/Scroll/OpenGamesList
@onready var empty_lbl:   Label         = $Panel/Margin/VBox/OpenGamesBox/EmptyLabel
@onready var status_lbl:  Label         = $Panel/Margin/VBox/StatusLabel

var _lobbies_request := HTTPRequest.new()
var _refresh_timer := Timer.new()
var _loading: bool = false

func _ready() -> void:
	join_panel.visible = false

	host_btn.pressed.connect(_on_host_pressed)
	join_btn.pressed.connect(_on_join_pressed)
	confirm_btn.pressed.connect(_on_confirm_pressed)
	code_input.text_submitted.connect(func(_t: String) -> void: _on_confirm_pressed())
	refresh_btn.pressed.connect(_refresh_open_games)

	NetworkManager.lobby_created.connect(_on_lobby_created)
	NetworkManager.lobby_joined.connect(_on_lobby_joined)
	NetworkManager.connection_failed.connect(_on_connection_failed)

	# Liste des parties publiques, interrogée en HTTP sur le relais.
	_lobbies_request.timeout = 6.0
	_lobbies_request.request_completed.connect(_on_lobbies_loaded)
	add_child(_lobbies_request)
	_refresh_timer.wait_time = _REFRESH_INTERVAL
	_refresh_timer.timeout.connect(_refresh_open_games)
	add_child(_refresh_timer)
	_refresh_timer.start()
	_refresh_open_games()

# ── Héberger ──────────────────────────────────────────────────────────────────

func _on_host_pressed() -> void:
	var player_name := _get_name()
	_set_ui_loading("Connexion au relais…")
	NetworkManager.host_game(player_name, not code_only_check.button_pressed)

# ── Rejoindre ─────────────────────────────────────────────────────────────────

func _on_join_pressed() -> void:
	join_panel.visible = not join_panel.visible
	if join_panel.visible:
		code_input.grab_focus()

func _on_confirm_pressed() -> void:
	var code := code_input.text.strip_edges()
	if code.length() != 4 or not code.is_valid_int():
		status_lbl.text = "Le code doit être 4 chiffres."
		return
	_join(code)

func _join(code: String) -> void:
	if _loading:
		return
	var player_name := _get_name()
	_set_ui_loading("Connexion au lobby %s…" % code)
	NetworkManager.join_game(code, player_name)

# ── Parties ouvertes ──────────────────────────────────────────────────────────

func _refresh_open_games() -> void:
	if _loading or _lobbies_request.get_http_client_status() != HTTPClient.STATUS_DISCONNECTED:
		return
	if _lobbies_request.request(NetworkManager.relay_http_url() + "/lobbies") != OK:
		_show_games_message("Impossible de récupérer les parties ouvertes.")

func _on_lobbies_loaded(result: int, response_code: int, _headers: PackedStringArray, body: PackedByteArray) -> void:
	if _loading:
		return
	if result != HTTPRequest.RESULT_SUCCESS or response_code != 200:
		_show_games_message("Impossible de récupérer les parties ouvertes.")
		return
	var parsed: Variant = JSON.parse_string(body.get_string_from_utf8())
	if not parsed is Dictionary or not parsed.get("lobbies") is Array:
		_show_games_message("Impossible de récupérer les parties ouvertes.")
		return
	_fill_games_list(parsed["lobbies"])

func _fill_games_list(lobbies: Array) -> void:
	for child in games_list.get_children():
		child.queue_free()
	if lobbies.is_empty():
		_show_games_message("Aucune partie ouverte pour l'instant.\nHéberge-en une !")
		return
	empty_lbl.visible = false
	for entry in lobbies:
		if entry is Dictionary:
			games_list.add_child(_make_game_row(entry))

func _show_games_message(msg: String) -> void:
	for child in games_list.get_children():
		child.queue_free()
	empty_lbl.text = msg
	empty_lbl.visible = true

func _make_game_row(entry: Dictionary) -> Button:
	var code := str(entry.get("code", ""))
	var row := Button.new()
	row.custom_minimum_size = Vector2(0, 56)
	row.focus_mode = Control.FOCUS_NONE
	row.mouse_default_cursor_shape = Control.CURSOR_POINTING_HAND
	row.tooltip_text = "Rejoindre la partie %s" % code
	row.add_theme_stylebox_override("normal", _row_style(Color(0.17, 0.23, 0.35)))
	row.add_theme_stylebox_override("hover", _row_style(Color(0.21, 0.31, 0.46)))
	row.add_theme_stylebox_override("pressed", _row_style(Color(0.27, 0.48, 0.62)))
	row.pressed.connect(_join.bind(code))

	var hbox := HBoxContainer.new()
	hbox.set_anchors_and_offsets_preset(Control.PRESET_FULL_RECT)
	hbox.offset_left = 16
	hbox.offset_right = -16
	hbox.add_theme_constant_override("separation", 12)
	hbox.mouse_filter = Control.MOUSE_FILTER_IGNORE
	row.add_child(hbox)

	var host_name := str(entry.get("host_name", "Joueur"))
	hbox.add_child(_row_label("Partie de %s" % host_name, Color("f5e6c8"), 20, true))
	var players := int(entry.get("players", 1))
	var max_players := int(entry.get("max_players", 4))
	hbox.add_child(_row_label("%d/%d" % [players, max_players], Color("a9dae6"), 18))
	hbox.add_child(_row_label("Rejoindre ›", Color("7fd6c2"), 18))
	return row

func _row_label(text: String, color: Color, font_size: int, expand: bool = false) -> Label:
	var lbl := Label.new()
	lbl.text = text
	lbl.vertical_alignment = VERTICAL_ALIGNMENT_CENTER
	lbl.mouse_filter = Control.MOUSE_FILTER_IGNORE
	lbl.add_theme_color_override("font_color", color)
	lbl.add_theme_font_size_override("font_size", font_size)
	if expand:
		lbl.size_flags_horizontal = Control.SIZE_EXPAND_FILL
		lbl.clip_text = true
		lbl.text_overrun_behavior = TextServer.OVERRUN_TRIM_ELLIPSIS
	return lbl

func _row_style(color: Color) -> StyleBoxFlat:
	var style := StyleBoxFlat.new()
	style.bg_color = color
	style.set_corner_radius_all(8)
	return style

# ── Callbacks NetworkManager ──────────────────────────────────────────────────

func _on_lobby_created(_code: String) -> void:
	get_tree().change_scene_to_file("res://Scenes/Lobby/WaitingRoom.tscn")

func _on_lobby_joined() -> void:
	get_tree().change_scene_to_file("res://Scenes/Lobby/WaitingRoom.tscn")

func _on_connection_failed(reason: String) -> void:
	_set_ui_loading("", false)
	match reason:
		"lobby_full":
			status_lbl.text = "Le lobby est déjà complet (4 joueurs maximum)."
		"lobby_not_found":
			status_lbl.text = "Ce lobby n'existe pas (ou plus)."
		"code_taken":
			status_lbl.text = "Impossible de créer la partie, réessaie."
		_:
			status_lbl.text = "Erreur : " + reason
	_refresh_open_games()

# ── Utilitaires ───────────────────────────────────────────────────────────────

func _get_name() -> String:
	var n := name_input.text.strip_edges()
	return n if n.length() > 0 else "Joueur"

func _set_btn_disabled(btn: Control, dis: bool) -> void:
	btn.mouse_filter = Control.MOUSE_FILTER_IGNORE if dis else Control.MOUSE_FILTER_STOP
	btn.modulate.a = 0.45 if dis else 1.0

func _set_ui_loading(msg: String, loading: bool = true) -> void:
	_loading = loading
	_set_btn_disabled(host_btn, loading)
	_set_btn_disabled(join_btn, loading)
	_set_btn_disabled(confirm_btn, loading)
	code_only_check.disabled = loading
	games_list.modulate.a = 0.45 if loading else 1.0
	status_lbl.text = msg
