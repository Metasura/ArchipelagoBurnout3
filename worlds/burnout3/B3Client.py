import asyncio
import os
import sys
import threading
import time
from asyncio import run_coroutine_threadsafe

if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
    from worlds.burnout3.items import ALL_ITEMS_BY_ID
    from worlds.burnout3.locations import ALL_MEDALS_LIST, ALL_OTHERS_LIST, ALL_RACE_LIST, ALL_CRASH_LIST, medal_events_for_type
else:
    from .items import ALL_ITEMS_BY_ID
    from .locations import ALL_MEDALS_LIST, ALL_OTHERS_LIST, ALL_RACE_LIST, ALL_CRASH_LIST, medal_events_for_type

from Utils import  init_logging
from CommonClient import CommonContext, server_loop, gui_enabled, ClientCommandProcessor, logger, get_base_parser

try:
    if __package__ in (None, ""):
        from pine import Pine
    else:
        from .pine import Pine
except ImportError:
    logger.error("PINE missing."); sys.exit(1)

ALL_GOLD_IDS = {event.ap_id * 10 + 3 for event in ALL_MEDALS_LIST}
ALL_RACE_GOLD_IDS = {event.ap_id * 10 + 3 for event in ALL_RACE_LIST}
ALL_CRASH_GOLD_IDS = {event.ap_id * 10 + 3 for event in ALL_CRASH_LIST}
EXPECTED_GAME_ID = "SLUS-21050"
MEDAL_MEMORY_SIGNATURE = (0x0051BE86, 0x0051BE8F, 0x0051BE92)
VALID_MEDAL_VALUES = {0x00, 0x01, 0x02, 0x03, 0xFF}

VAL_UNLOCKED = 0x01
VAL_LOCKED = 0x00
VAL_BRONZE, VAL_SILVER, VAL_GOLD = 0x01, 0x02, 0x03
CHECKS_START = min(e.addr_check for e in ALL_MEDALS_LIST + ALL_OTHERS_LIST)
CHECKS_END = max(e.addr_check for e in ALL_MEDALS_LIST + ALL_OTHERS_LIST)
UNLOCKS_START = min(i.addr_unlock for i in ALL_ITEMS_BY_ID.values() if i.addr_unlock is not None)
UNLOCKS_END = max(i.addr_unlock for i in ALL_ITEMS_BY_ID.values() if i.addr_unlock is not None)
CURRENT_EVENT_ADDRESS = 0x01E901C8
CRASH_STATE_ADDRESS = 0x0064EC9A

class BT3CommandProcessor(ClientCommandProcessor):
    def _cmd_showmedals(self):
        """Show medal progression."""
        
        if not self.ctx.server_task:
            logger.info("You are not connected to the server.")
            return

        if not hasattr(self.ctx, 'victory_ids') or not self.ctx.victory_ids:
            logger.info("Goal not defined ! Please wait until sync is done.")
            return

        server_checked_set = set(self.ctx.checked_locations)
        obtained = len(server_checked_set.intersection(self.ctx.victory_ids))
        
        required = getattr(self.ctx, 'required_golds', 173)
        
        medal_names = ["Bronze", "Silver", "Gold"]
        medal_str = medal_names[self.ctx.medal_type] if hasattr(self.ctx, 'medal_type') else "Gold"
        
        mode_str = ""
        if getattr(self.ctx, 'gamemode', 0) == 1: mode_str = " (Races only)"
        elif getattr(self.ctx, 'gamemode', 0) == 2: mode_str = " (Crashs only)"

        logger.info("--- Progress ---")
        logger.info(f"{medal_str} medals obained : {obtained} / {required}{mode_str}")
        
        if obtained <= required:
            logger.info(f"You still need {required - obtained} medals.")
        else:
            pass
       
    
    def _cmd_deathlink(self):
        """Enable or disable DeathLinks."""
        self.ctx.death_link_enabled = not getattr(self.ctx, "death_link_enabled", False)
        
        if self.ctx.death_link_enabled:
            self.ctx.tags.add("DeathLink")
            logger.info("DeathLink enabled !")
        else:
            self.ctx.tags.discard("DeathLink")
            logger.info("DeathLink disabled !")
            
        run_coroutine_threadsafe(
            self.ctx.send_msgs([{"cmd": "ConnectUpdate", "tags": list(self.ctx.tags)}]),
            self.ctx.loop
        )

class PS2Context(CommonContext):

    command_processor = BT3CommandProcessor

    def __init__(self, server_address, password):
        super().__init__(server_address, password)
        self.game = "Burnout 3"
        self.items_handling = 0b111
        self.pine = Pine()
        self.connected_to_pcsx2 = False
        self.keep_running = True
        self.last_deathlink = 0
        self.pcsx2_game_id = None
        self.required_golds = 173
        self.gamemode = 0
        self.medal_type = 2
        self.victory_ids = set()

    def on_package(self, cmd: str, args: dict):
        super().on_package(cmd, args)
        if cmd == "Connected":
            if "slot_data" in args:
                slot_data = args["slot_data"]

                self.death_link_enabled = bool(slot_data.get("death_link", 0))

                if "gameplay_mode" in slot_data and "req_golds" in slot_data:
                    self.gamemode = slot_data["gameplay_mode"]
                    self.required_golds = slot_data["req_golds"]
                    self.medal_type = slot_data.get("req_medal_type", 2)
                    offset = self.medal_type + 1

                    source_list = ALL_MEDALS_LIST
                    if self.gamemode == 1: source_list = ALL_RACE_LIST
                    elif self.gamemode == 2: source_list = ALL_CRASH_LIST
                    source_list = medal_events_for_type(source_list, self.medal_type)

                    self.victory_ids = {event.ap_id * 10 + offset for event in source_list}

                    medal_name = ["Bronze", "Silver", "Gold"][self.medal_type]

                    mode_str = ""
                    if self.gamemode == 1: mode_str = "Race "
                    elif self.gamemode == 2: mode_str = "Crash "

                    logger.info(f"Goal : Obtain {self.required_golds} {mode_str}{medal_name} Medals.")
                
                
                if getattr(self, "death_link_enabled", False):
                    self.tags.add("DeathLink")
                    from asyncio import run_coroutine_threadsafe
                    run_coroutine_threadsafe(
                        self.send_msgs([{"cmd": "ConnectUpdate", "tags": list(self.tags)}]),
                        self.loop
                    )
        # "Bounced" DeathLink packets are already dispatched to on_deathlink by CommonClient
        # (with de-duplication on last_death_link), so they must not be handled again here.

    def on_deathlink(self, data: dict):
        # Remember this death so CommonClient ignores duplicates of the same packet.
        self.last_death_link = data.get("time", self.last_death_link)

        if not getattr(self, "death_link_enabled", False):
            return

        source = data.get("source", "An other player")

        if source == self.username:
            return

        # The crash we are about to trigger must not be sent back as a new DeathLink.
        self.last_deathlink_time = time.time()

        try:
            self.pine.write_int8(0x00197000, 1)
        except Exception as e:
            logger.error(f"PINE ERROR : {e}")

    def run_gui(self):
        from kvui import GameManager

        class PS2Manager(GameManager):
            logging_pairs = [("Client", "Archipelago")]
            base_title = "Archipelago Burnout 3 Client"

        self.ui = PS2Manager(self)
        self.ui_task = asyncio.create_task(self.ui.async_run(), name="ui")
    
    async def server_auth(self, password_requested: bool = False):
        if password_requested and not self.password:
            await super().server_auth(password_requested)
            return
        
        await self.get_username()
        await self.send_connect()

    async def get_username(self):
        if not self.auth:
            self.auth = self.username
            if not self.auth:
                logger.info('Enter slot name:')
                self.auth = await self.console_input()

    def event_invalid_slot(self):
        raise Exception('Invalid Slot; please verify that you have connected to the correct world.')

def update_dynamic_values(ctx: PS2Context):
    if not ctx.connected_to_pcsx2:
        return

    try:
        in_game = ctx.pine.read_int8(0x01D6E204)
        if in_game != 0:
            return

        cursor_pos = ctx.pine.read_int8(0x01E895E8)
        if cursor_pos != 0:
            return

        etat_serveur = "CONNECTED" if ctx.server_task else "DISCONNECTED"
        
        server_checked_set = set(ctx.checked_locations)
        obtained = len(server_checked_set.intersection(ctx.victory_ids)) if ctx.victory_ids else 0
        required = getattr(ctx, 'required_golds', 173)
        val_obtained = f"{obtained}/{required}"
        
        medal_names = ["BRONZE", "SILVER", "GOLD"] 
        current_medal_idx = getattr(ctx, 'medal_type', 2) 
        val_medal = medal_names[current_medal_idx] if current_medal_idx < len(medal_names) else "GOLD"
        mode_value = getattr(ctx, 'gamemode', 0)
        
        if mode_value == 1:
            gamemode = 'RACE'
        elif mode_value == 2:
            gamemode = 'CRASH'
        else:
            gamemode = 'ALL MEDALS'
        
        
        deathlink_status = "ON" if 'DeathLink' in ctx.tags else "OFF"

        def write_utf16(address, text):
            ctx.pine.write_bytes(address, (text + '\0').encode('utf-16le'))

        write_utf16(0x01E94F4C, etat_serveur)    
        write_utf16(0x01E94F6C, val_obtained)    
        write_utf16(0x01E94F8C, val_medal)       
        write_utf16(0x01E94FAC, gamemode)        
        write_utf16(0x01E94FCC, deathlink_status)

    except Exception:
        pass     

def try_connect_pine(ctx: PS2Context):
    try:
        game_id = ctx.pine.get_game_id().strip().upper().replace("_", "-")
        if game_id != EXPECTED_GAME_ID:
            if ctx.pcsx2_game_id != game_id:
                logger.error(
                    f"[PINE] Wrong game loaded: {game_id or 'unknown'}. "
                    f"Expected Burnout 3 ({EXPECTED_GAME_ID}); medal checks disabled."
                )
            ctx.pcsx2_game_id = game_id
            ctx.connected_to_pcsx2 = False
            return False

        signature = tuple(ctx.pine.read_int8(address) for address in MEDAL_MEMORY_SIGNATURE)
        if any(value not in VALID_MEDAL_VALUES for value in signature):
            if ctx.pcsx2_game_id != game_id:
                logger.error(
                    "[PINE] Burnout 3 memory signature did not match. "
                    "The full game is required; medal checks disabled."
                )
            ctx.pcsx2_game_id = game_id
            ctx.connected_to_pcsx2 = False
            return False

        ctx.pcsx2_game_id = game_id
        if not ctx.connected_to_pcsx2:
            logger.info("[PINE] Connected to PCSX2 !")
            ctx.connected_to_pcsx2 = True
        return True
    except Exception:
        if ctx.connected_to_pcsx2:
            logger.warning("[PINE] Connexion lost...")
            ctx.connected_to_pcsx2 = False
        return False

def read_snapshot(ctx, start, end):
    """Reads [start, end] in one pass (8 bytes per PINE request instead of 1)."""
    data = ctx.pine.read_bytes(start, end - start + 1)
    return lambda address: data[address - start]


def check_locations(ctx, loop_count):
    if loop_count % 3 != 0: return
    try:
        read = read_snapshot(ctx, CHECKS_START, CHECKS_END)
    except Exception as e:
        logger.debug(f"[PINE] check_locations read failed: {e}")
        return

    # If any medal byte holds a value the game never writes, this memory is not Burnout 3
    # save data (demo ELF, another game, loading screen...). Ignore the whole scan.
    invalid = [event.name for event in ALL_MEDALS_LIST if read(event.addr_check) not in VALID_MEDAL_VALUES]
    if invalid:
        if not getattr(ctx, "invalid_scan_logged", False):
            logger.warning(f"[PINE] Unexpected medal memory ({len(invalid)} invalid values), checks paused.")
            ctx.invalid_scan_logged = True
        return
    ctx.invalid_scan_logged = False

    new_checks = []
    for event in ALL_MEDALS_LIST:
        medal_val = read(event.addr_check)
        if medal_val == 0xFF: continue
        loc_bronze = event.ap_id * 10 + 1
        loc_silver = event.ap_id * 10 + 2
        loc_gold   = event.ap_id * 10 + 3
        if "Face-Off" not in event.name and medal_val >= VAL_BRONZE and loc_bronze not in ctx.locations_checked:
            new_checks.append(loc_bronze); 
            
        if "Face-Off" not in event.name and medal_val >= VAL_SILVER and loc_silver not in ctx.locations_checked:
            new_checks.append(loc_silver); 
            
        if medal_val >= VAL_GOLD and loc_gold not in ctx.locations_checked:
            new_checks.append(loc_gold); 
    
    for other in ALL_OTHERS_LIST:
        other_val = read(other.addr_check)

        if other_val == 0x00: continue

        if other_val >= VAL_UNLOCKED and other.ap_id not in ctx.locations_checked:
            new_checks.append(other.ap_id)

    if new_checks:
        ctx.locations_checked.update(new_checks)
        if ctx.loop:
            run_coroutine_threadsafe(ctx.send_msgs([{"cmd": "LocationChecks", "locations": new_checks}]), ctx.loop)

def enforce_state(ctx, loop_count):
    if loop_count % 2 != 0: return
    received_ids = set()
    for item in list(ctx.items_received):
        received_ids.add(item.item)
    try:
        read = read_snapshot(ctx, UNLOCKS_START, UNLOCKS_END)
    except Exception as e:
        logger.debug(f"[PINE] enforce_state read failed: {e}")
        return
    for ap_id, game_item in ALL_ITEMS_BY_ID.items():
        if game_item.addr_unlock is None:
            continue

        target_value = VAL_UNLOCKED if ap_id in received_ids else VAL_LOCKED

        try:
            current_val = read(game_item.addr_unlock)
            if target_value == VAL_LOCKED:
                if current_val != VAL_LOCKED:
                    ctx.pine.write_int8(game_item.addr_unlock, VAL_LOCKED)          
            elif target_value == VAL_UNLOCKED:
                if current_val == VAL_LOCKED: 
                    ctx.pine.write_int8(game_item.addr_unlock, VAL_UNLOCKED)
                    #logger.info(f"[UNLOCK] {game_item.name} unlocked !")
        except Exception:
            pass

def check_victory(ctx):
    if ctx.finished_game:
        return
    
    checked_targets = set(ctx.checked_locations).intersection(ctx.victory_ids)
    
    if len(checked_targets) >= ctx.required_golds:
        logger.info(f"Victory ! {len(checked_targets)} medals obtained (Req: {ctx.required_golds})")
        from NetUtils import ClientStatus
        run_coroutine_threadsafe(
            ctx.send_msgs([{"cmd": "StatusUpdate", "status": ClientStatus.CLIENT_GOAL}]),
            ctx.loop
        )
        ctx.finished_game = True


def current_event_is_crash(ctx: PS2Context):
    if ctx.gamemode == 1:
        return False
    if ctx.gamemode == 2:
        return True

    event_index = ctx.pine.read_int32(CURRENT_EVENT_ADDRESS)
    if 0 <= event_index < len(ALL_MEDALS_LIST):
        return event_index >= len(ALL_RACE_LIST)
    return None


def check_death(ctx: PS2Context):
    if not getattr(ctx, "death_link_enabled", False):
        return

    try:
        is_crashing = ctx.pine.read_int8(CRASH_STATE_ADDRESS)
        event_is_crash = current_event_is_crash(ctx)
    except Exception:
        return
    if is_crashing == 1 and getattr(ctx, "last_crash_state", 0) == 0:
        if event_is_crash is False:
            current_time = time.time()
            if current_time - getattr(ctx, "last_deathlink_time", 0) > 5.0:
                message = {
                    "time": current_time,
                    "cause": "crashed.",
                    "source": ctx.username,
                }

                from asyncio import run_coroutine_threadsafe
                run_coroutine_threadsafe(
                    ctx.send_msgs([{"cmd": "Bounce", "tags": ["DeathLink"], "data": message}]),
                    ctx.loop
                )

                ctx.last_deathlink_time = current_time
            
    ctx.last_crash_state = is_crashing


def pine_thread_loop(ctx: PS2Context):
    logger.info("--- PINE Thread Started ---")
    loop_count = 0
    
    while ctx.keep_running:
        try:
            if not try_connect_pine(ctx):
                time.sleep(2)
                continue
        except Exception:
            time.sleep(2)
            continue
        if ctx.slot is not None:
            # A single failure (e.g. PCSX2 closed mid-tick) must not kill the tracking thread.
            try:
                enforce_state(ctx, loop_count)
                check_locations(ctx, loop_count)
                check_death(ctx)
                update_dynamic_values(ctx)
                if loop_count % 3 == 0:
                    check_victory(ctx)
            except Exception as e:
                logger.debug(f"[PINE] tick error: {e}")

        loop_count += 1
        time.sleep(0.5)

    #logger.info("--- PINE Thread stopped ---")

async def async_main(args):
    init_logging("Burnout3Client", exception_logger="Client")
    ctx = PS2Context(args.connect, args.password)
    ctx.server_task = asyncio.create_task(server_loop(ctx), name="server loop")

    if args.username:
        ctx.auth = args.username
        ctx.username = args.username
    
    ctx.loop = asyncio.get_running_loop()

    if gui_enabled:
        ctx.run_gui()
        await asyncio.sleep(0)
        logger.info("GUI Launched")
    else:
        pine_thread = threading.Thread(target=pine_thread_loop, args=(ctx,), daemon=True)
        pine_thread.start()
        await ctx.server_task

    if gui_enabled:
        pine_thread = threading.Thread(target=pine_thread_loop, args=(ctx,), daemon=True)
        pine_thread.start()
        await ctx.ui_task

    ctx.keep_running = False

def main(connect=None, password=None):
    parser = get_base_parser()
    parser.add_argument("username", nargs="?", help="Player Name")
    args = parser.parse_args()

    if connect: 
        args.connect = connect
    if password:
        args.password = password

    if sys.platform == 'win32':
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    
    try:
        asyncio.run(async_main(args))
    except KeyboardInterrupt:
        pass
    except Exception as e:
        print(f"Fatal Error : {e}")

        input("Press Enter to continue ...")

if __name__ == '__main__':
    main()