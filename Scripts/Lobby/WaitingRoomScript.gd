extends Control

@onready var code_lbl:     Label         = $Panel/Margin/VBox/CodeRow/CodeLabel
@onready var copy_btn:     Control       = $Panel/Margin/VBox/CodeRow/CopyBtn
@onready var private_check: CheckBox     = $Panel/Margin/VBox/PrivateCheck
@onready var player_list:  VBoxContainer = $Panel/Margin/VBox/PlayerList
@onready var players_number: Label        = $Panel/Margin/VBox/PlayersTitle
@onready var start_btn:    Control       = $Panel/Margin/VBox/StartBtn
@onready var quit_btn:     Control       = $Panel/Margin/VBox/QuitBtn

var _copy_tween: Tween

func _ready() -> void:
	var is_host: bool = NetworkManager.is_host

	# Code affiché à tout le monde, copiable dans le presse-papier pour le partager.
	code_lbl.text = "Code : %s" % NetworkManager.lobby_code
	copy_btn.pressed.connect(_on_copy_pressed)

	# Seul l'hôte choisit si la partie apparaît dans la liste de l'accueil.
	private_check.visible = is_host
	private_check.set_pressed_no_signal(not NetworkManager.lobby_public)
	private_check.toggled.connect(_on_private_toggled)

	# Le bouton Démarrer est réservé à l'hôte
	start_btn.visible = is_host

	_refresh_list()

	NetworkManager.player_list_changed.connect(_refresh_list)
	NetworkManager.game_started.connect(_on_game_started)

	start_btn.pressed.connect(_on_start_pressed)
	quit_btn.pressed.connect(_on_quit_pressed)

# ── Rafraîchir la liste ───────────────────────────────────────────────────────

func _refresh_list() -> void:
	for child in player_list.get_children():
		child.queue_free()
	for id in NetworkManager.players:
		var lbl := Label.new()
		var data: Dictionary = NetworkManager.players[id]
		lbl.text = "• " + data.get("name", "Joueur")
		lbl.add_theme_font_size_override("font_size", 22)
		lbl.add_theme_color_override("font_color", Color("f5e6c8"))
		player_list.add_child(lbl)
	players_number.text = "Joueurs : %d/4" % NetworkManager.players.size()

# ── Boutons ───────────────────────────────────────────────────────────────────

func _on_copy_pressed() -> void:
	DisplayServer.clipboard_set(NetworkManager.lobby_code)
	copy_btn.text = "Copié !"
	if _copy_tween:
		_copy_tween.kill()
	_copy_tween = create_tween()
	_copy_tween.tween_callback(func() -> void: copy_btn.text = "Copier").set_delay(1.5)

func _on_private_toggled(is_private: bool) -> void:
	NetworkManager.set_lobby_public(not is_private)

func _on_start_pressed() -> void:
	NetworkManager.start_game()

func _on_quit_pressed() -> void:
	NetworkManager.disconnect_from_lobby()
	get_tree().change_scene_to_file("res://Scenes/Main.tscn")

# ── Démarrage de la partie ────────────────────────────────────────────────────

func _on_game_started() -> void:
	get_tree().change_scene_to_file("res://Scenes/Lobby/SelectGames.tscn")
