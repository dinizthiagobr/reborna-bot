"""Build the native instrumentation agent for the verified C1 client."""

import json

from .client_skills import SKILL_AGENT, SKILL_CONFIG
from .world import RECENT_ATTACK_TIMEOUT

ENGINE_SHA256 = "bedba5a1d1e1b8e09b1716594a5afdb6b792390970c3553ae086c0db7d479c32"
NWINDOW_SHA256 = "bdcfc8ccfff09c108db22ce879649fd60c319e53fc5c2c1f79b5498cd0086b0e"
WINDRV_SHA256 = "1a8940a442e561220c056157b855f727d3747bb6d8f11eeb04ff9d58bfb41c1c"
ON_USER_INFO = "?OnUserInfo@UGameEngine@@UAEHPAUUser@@ABVFVector@@HHHDD@Z"
ON_CHAR_INFO = "?OnCharInfo@UGameEngine@@UAEHPAUUser@@ABVFVector@@HAAVL2ParamStack@@@Z"
ON_NPC_INFO = "?OnNpcInfo@UGameEngine@@UAEHPAUUser@@ABVFVector@@HABV?$TArray@H@@AAVL2ParamStack@@@Z"
DELETE_USER = "?OnDeleteUser@UGameEngine@@UAEHPAUUser@@HH@Z"
CHANGE_WAIT_TYPE = "?OnChangeWaitType@UGameEngine@@UAEHPAUUser@@HVFVector@@@Z"
IS_ME = "?IsMe@User@@QBEHXZ"
GET_MY_PAWN = "?GetMyPawn@UGameEngine@@QAEPAVAPawn@@XZ"
GET_MASTER_LEVEL = "?GetMasterLevel@UGameEngine@@UAEPAVUMasterLevel@@XZ"
GROUND_LINE_CHECK = "?L2SingleLineCheck@UMasterLevel@@UAEHAAUFCheckResult@@PAVAActor@@ABVFVector@@2K2@Z"
GET_SELF_USER = "?GetSelfUser@APawn@@QAEPBUUser@@XZ"
IS_RANGED_WEAPON = "?IsEquipRangeAttackItem@APawn@@QBEHXZ"
IS_ATTACKING = "?IsAttacking@APawn@@QBEHXZ"
IS_ATTACK_INTENDED = "?IsAttackIntend@APawn@@QAEHXZ"
GAME_ENGINE = "?GEngine@@3PAVUEngine@@A"
USER_NAMES = (
    "?GetName@User@@UBEPB_WXZ",
    "?GetRealName@User@@QBEPB_WXZ",
    "?GetClassNamePointer@User@@QAEPA_WXZ",
    "?GetNickName@User@@QAEPA_WXZ",
)
GAME_DATA = "?GL2GameData@@3VFL2GameData@@A"
GET_NPC_NAME = "?GetNpcName@FL2GameData@@QAEPB_WH@Z"
GET_NPC_EXTRA_DATA = "?GetNPCExtraDataFromNPCGrp@User@@QAE_NHW4ENIPT@NPCINFO_PACKETTYPE@@@Z"
CONTROLLER_TICK = "?Tick@ALineagePlayerController@@UAEHMW4ELevelTick@@@Z"
TARGET_SELECTED = "?OnMyTargetSelected@UGameEngine@@UAEHHPAUUser@@HPAUItem@@PAUFServerStaticObject@@PAUFVehicle@@H@Z"
TARGET_UNSELECTED = "?OnTargetUnselected@UGameEngine@@UAEHPAUUser@@VFVector@@H@Z"
VALIDATE_LOCATION = "?OnValidateLocation@UGameEngine@@UAEHPAUUser@@DABVFVector@@H@Z"
HP_UPDATE = "?OnHpUpdate@UGameEngine@@UAEHPAUUser@@0HH@Z"
MAX_HP_UPDATE = "?OnMaxHpUpdate@UGameEngine@@UAEHPAUUser@@H@Z"
MP_UPDATE = "?OnMpUpdate@UGameEngine@@UAEHPAUUser@@0HH@Z"
MAX_MP_UPDATE = "?OnMaxMpUpdate@UGameEngine@@UAEHPAUUser@@H@Z"
EXP_UPDATE = "?OnExpUpdate@UGameEngine@@UAEHPAUUser@@_J@Z"
ATTACK_START = "?OnAutoAttackStart@UGameEngine@@UAEHPAUUser@@@Z"
ATTACK_STOP = "?OnAutoAttackStop@UGameEngine@@UAEHPAUUser@@@Z"
ATTACK_CANCELED = "?OnAttackCanceled@UGameEngine@@UAEHPAUUser@@@Z"
ATTACK_WITH_TARGET = "?OnAttack@UGameEngine@@UAEHPAUUser@@0HHHHHABVFVector@@HH1@Z"
SETUP_GAUGE = "?OnSetupGaugePacket@UGameEngine@@UAEXAAVL2ParamStack@@@Z"
PARAM_STACK_TOP = "?Top@L2ParamStack@@QAE_JXZ"
MOVE_START = "?OnMoveToLocation@UGameEngine@@UAEHPAUUser@@ABVFVector@@1@Z"
MOVE_STOP = "?OnStopMove@UGameEngine@@UAEHPAUUser@@VFVector@@H@Z"
DROP_ITEM = "?OnDropItem@UGameEngine@@UAEHPAUUser@@PAUItem@@VFVector@@VFRotator@@@Z"
SPAWN_ITEM = "?OnSpawnItem@UGameEngine@@UAEHPAUItem@@VFVector@@ABVFRotator@@@Z"
DELETE_ITEM = "?OnDeleteItem@UGameEngine@@UAEHPAUItem@@@Z"
GET_ITEM = "?OnGetItem@UGameEngine@@UAEHPAUUser@@PAUItem@@VFVector@@@Z"
DIE = "?OnDie@UGameEngine@@UAEHPAUUser@@AAVL2ParamStack@@_N@Z"
REVIVE = "?OnRevive@UGameEngine@@UAEHPAUUser@@@Z"
MAKE_BOT_CAPTCHA_IMAGE = "?MakeBotCaptChaImage@UGameEngine@@UAEXABHPBE@Z"
NOTIFY_CAPTCHA_IMAGE = "?NotifyCaptchaImage@UGameEngine@@UAEXPAVUTexture@@@Z"
UI_CAPTURE = (
    "?execGetAppSeconds@UUIScript@@QAEXAAUFFrame@@QAX@Z",
    "?execGetPlayerInfo@UUIScript@@QAEXAAUFFrame@@QAX@Z",
    "?execGetUserInfo@UUIScript@@QAEXAAUFFrame@@QAX@Z",
    "?execGetTargetInfo@UUIScript@@QAEXAAUFFrame@@QAX@Z",
    "?execRequestItemList@UUIScript@@QAEXAAUFFrame@@QAX@Z",
)
UFUNCTION_STATIC_CLASS = "?StaticClass@UFunction@@SAPAVUClass@@XZ"
STATIC_FIND_OBJECT = "?StaticFindObject@UObject@@SAPAV1@PAVUClass@@PAV1@PB_WHH@Z"
PROCESS_EVENT = "?ProcessEvent@UObject@@UAEXPAVUFunction@@PAX1@Z"
CLIENT_STATE_RVA = 0x00BBFF58
ACTION_REQUEST_RVA = 0x002EE3F0
MOVEMENT_REQUEST_RVA = 0x002EE790
SET_DIALOG_BOX_RVA = 0x007459F0
RESTART_RESPONSE_RESULT_RVA = 0x003CD8BD

AGENT_TEMPLATE = r"""
'use strict';

const config = __CONFIG__;
const npcIdsByUser = new Map();
const npcLocationsByUser = new Map();
const deadNpcUsers = new Set();
const playerUsers = new Set();
const incomingAttackTimes = new Map();
const otherPlayerAttackTimes = new Map();
const dropsByItem = new Map();
const commands = [];
const setupGaugeCalls = new Map();
let installed = false;
let installTimer = null;
let isMe = null;
let getMyPawn = null;
let getMasterLevel = null;
let groundLineCheck = null;
let getSelfUser = null;
let isRangedWeapon = null;
let isAttacking = null;
let isAttackIntended = null;
let gameEngineAddress = ptr(0);
let gameData = ptr(0);
let getNpcName = null;
let userNameGetters = [];
let playerUser = ptr(0);
let currentTarget = ptr(0);
let getDisplayedTarget = null;
let uiScript = ptr(0);
let clientStateAddress = ptr(0);
let actionRequest = null;
let movementRequest = null;
let movementActor = ptr(0);
let movementCalibrationLearned = false;
let clientViewport = ptr(0);
let selectedCharacterIndex = null;
let clientFocusOverride = false;
const clientFocusReplacements = [];
const lastFocusWindows = {};
let lastWindowFocusMessage = null;
let refreshInputContext = null;
const focusSensitiveCommands = new Set([
    'select', 'cancel', 'restart', 'attack', 'cast-skill', 'select-self', 'probe-self-selection',
    'cast-buff', 'pickup', 'stance', 'move', 'stop', 'refresh-input-context'
]);
let worldReady = false;
let worldGeneration = 0;
let controllerTickNumber = 0;
let lastPlayerPositionSampleAt = 0;
let publishedPlayerPosition = null;
let publishedRangedWeapon = null;
let publishedCombatBusy = null;
let bowAttackReadyAt = 0;
let recentlyDeletedDrops = [];
let playerInfoQueued = false;
let playerDeathPending = false;
let inventorySnapshotPending = true;
let inventorySnapshotFailures = 0;
let inventorySnapshotRetryAt = 0;
let getInventoryContainer = null;
let inventoryManagerAddress = ptr(0);
const reflectedFunctions = new Map();
let processEvent = null;
let getUFunctionClass = null;
let staticFindObject = null;
const player = {
    name: '',
    position: { x: 0, y: 0, z: 0 },
    hp: null,
    maxHp: null,
    mp: null,
    maxMp: null,
    level: null,
    experience: null,
    target: null,
    rangedWeapon: null,
    combatBusy: false,
    sitting: null,
    state: 'idle',
    dead: false
};

function reportError(stage, error) {
    send({
        type: 'agent-error',
        stage: stage,
        message: String(error),
        stack: error && error.stack ? String(error.stack) : null
    });
}

function readVector(address) {
    if (address.isNull()) {
        return { x: 0, y: 0, z: 0 };
    }

    return {
        x: address.readFloat(),
        y: address.add(4).readFloat(),
        z: address.add(8).readFloat()
    };
}

function writeVector(address, value) {
    address.writeFloat(value.x);
    address.add(4).writeFloat(value.y);
    address.add(8).writeFloat(value.z);
}

function combineUnsignedInt64(low, high) {
    return low + high * 0x100000000;
}

function withClientFocus(action) {
    const previous = clientFocusOverride;
    clientFocusOverride = true;
    try {
        return action();
    } finally {
        clientFocusOverride = previous;
    }
}

function installBackgroundMovement(winDrv) {
    const gameWindow = ptr(config.gameWindow);
    if (gameWindow.isNull()) {
        return;
    }

    const user32 = Process.getModuleByName('user32.dll');
    const postMessage = new NativeFunction(
        user32.getExportByName('PostMessageW'),
        'int',
        ['pointer', 'uint32', 'pointer', 'pointer'],
        'stdcall'
    );
    const sendMessage = new NativeFunction(
        user32.getExportByName('SendMessageW'),
        'pointer',
        ['pointer', 'uint32', 'pointer', 'pointer'],
        'stdcall'
    );
    const causeInputEvent = new NativeFunction(
        winDrv.getExportByName(config.viewportCauseInputEvent),
        'int',
        ['pointer', 'int32', 'int32', 'float'],
        'thiscall'
    );
    for (const name of ['GetForegroundWindow', 'GetActiveWindow', 'GetFocus']) {
        const address = user32.getExportByName(name);
        let original = null;
        const replacement = new NativeCallback(() => {
            const actualWindow = original();
            lastFocusWindows[name] = actualWindow.toString();
            if (clientFocusOverride) {
                return gameWindow;
            }

            return actualWindow;
        }, 'pointer', [], 'stdcall');
        const originalAddress = Interceptor.replaceFast(address, replacement);
        original = new NativeFunction(originalAddress, 'pointer', [], 'stdcall');
        clientFocusReplacements.push(replacement);
    }

    Interceptor.attach(winDrv.getExportByName(config.viewportWndProc), {
        onEnter(args) {
            clientViewport = ptr(this.context.ecx);

            const message = args[0].toUInt32();
            if ([config.windowActivate, config.windowSetFocus, config.windowKillFocus,
                 config.windowActivateApp, config.windowNcActivate].includes(message)) {
                lastWindowFocusMessage = {
                    message: message,
                    wParam: args[1].toUInt32(),
                    timestamp: Date.now()
                };
            }

            if (message === config.windowActivate && (args[1].toUInt32() & 0xffff) === 0) {
                args[1] = ptr(1);
            }

            if ([config.windowActivateApp, config.windowNcActivate].includes(message)
                    && args[1].toUInt32() === 0) {
                args[1] = ptr(1);
            }

            this.restoreFocus = message === config.windowKillFocus;
        },
        onLeave() {
            if (this.restoreFocus) {
                postMessage(gameWindow, config.windowSetFocus, ptr(0), ptr(0));
            }
        }
    });

    function pulseMouseClick() {
        if (clientViewport.isNull()) {
            return {
                performed: false,
                viewport: clientViewport.toString(),
                pressResult: 0,
                releaseResult: 0
            };
        }

        const pressResult = causeInputEvent(
            clientViewport,
            config.mouseOneInputKey,
            config.pressInputAction,
            1
        );
        const releaseResult = causeInputEvent(
            clientViewport,
            config.mouseOneInputKey,
            config.releaseInputAction,
            0
        );

        return {
            performed: pressResult !== 0 && releaseResult !== 0,
            viewport: clientViewport.toString(),
            pressResult: pressResult,
            releaseResult: releaseResult
        };
    }

    function activateClientViewport() {
        // Mirror the observed foreground transition synchronously so WinDrv processes every
        // notification while withClientFocus still supplies the game window to focus queries.
        const messages = [
            [config.windowActivateApp, 1, 0],
            [config.windowNcActivate, 1, 0],
            [config.windowActivate, 1, 0],
            [config.windowSetFocus, 0, 0]
        ];

        return messages.map(item => sendMessage(
            gameWindow,
            item[0],
            ptr(item[1]),
            ptr(item[2])
        ).toString());
    }

    refreshInputContext = (attempt) => {
        const activation = activateClientViewport();
        const mouseClick = pulseMouseClick();
        send({
            type: 'input-context-refresh',
            attempt: attempt,
            gameWindow: gameWindow.toString(),
            activation: activation,
            mouseClick: mouseClick,
            focusWindows: Object.assign({}, lastFocusWindows),
            lastWindowFocusMessage: lastWindowFocusMessage
        });

        return mouseClick.performed;
    };

    // The dashboard normally owns the real foreground window when it attaches.
    // Prime WinDrv's activation state without stealing Windows focus.
    withClientFocus(activateClientViewport);
}

function installHumanCheckHooks(core, engine, nwindow) {
    for (const name of config.captchaHooks) {
        Interceptor.attach(engine.getExportByName(name), {
            onEnter() {
                send({ type: 'captcha-challenge', source: name });
            }
        });
    }

    Interceptor.attach(nwindow.base.add(config.setDialogBoxRva), {
        onEnter() {
            send({ type: 'dialog-box', source: 'NCModalessDialogBox::SetDialogBox' });
        }
    });

    let htmlDialogFunction = ptr(0);
    let characterSelectFunction = ptr(0);
    let setSelectedCharacterFunction = ptr(0);
    let nextFunctionLookupAt = 0;
    Interceptor.attach(core.getExportByName(config.processEvent), {
        onEnter(args) {
            const now = Date.now();
            if (now >= nextFunctionLookupAt && (htmlDialogFunction.isNull()
                    || characterSelectFunction.isNull() || setSelectedCharacterFunction.isNull())) {
                nextFunctionLookupAt = now + 1000;
                htmlDialogFunction = findReflectedFunction('SetHtmlDialogMsg', config.htmlDialogFunctionNames);
                characterSelectFunction = findReflectedFunction(
                    'RequestCharacterSelect',
                    config.characterSelectFunctionNames
                );
                setSelectedCharacterFunction = findReflectedFunction(
                    'SetSelectedCharacter',
                    config.setSelectedCharacterFunctionNames
                );
            }

            const targetFunction = ptr(args[0]);
            if (!htmlDialogFunction.isNull() && targetFunction.equals(htmlDialogFunction)) {
                send({ type: 'html-dialog', source: 'SetHtmlDialogMsg' });
            }

            if ((!characterSelectFunction.isNull() && targetFunction.equals(characterSelectFunction))
                    || (!setSelectedCharacterFunction.isNull()
                        && targetFunction.equals(setSelectedCharacterFunction))) {
                const parameters = ptr(args[1]);
                if (!parameters.isNull()) {
                    const candidate = parameters.readS32();
                    if (candidate >= 0 && candidate < config.maximumCharacterSlots) {
                        selectedCharacterIndex = candidate;
                    }
                }
            }
        },
        onLeave() {
            if (!worldReady) {
                dispatchNextCommand();
            }
        }
    });
}

function installRestartHooks(engine) {
    const responseResultAddress = engine.base.add(config.restartResponseResultRva);
    Interceptor.attach(responseResultAddress, {
        onEnter() {
            const accepted = this.context.ebx.toInt32() !== 0;
            if (accepted) {
                worldGeneration += 1;
                worldReady = false;
                movementActor = ptr(0);
                uiScript = ptr(0);
                playerUser = ptr(0);
                currentTarget = ptr(0);
                player.target = null;
                player.sitting = null;
                publishedPlayerPosition = null;
                publishedRangedWeapon = null;
                publishedCombatBusy = null;
                incomingAttackTimes.clear();
                otherPlayerAttackTimes.clear();
                npcIdsByUser.clear();
                npcLocationsByUser.clear();
                deadNpcUsers.clear();
                playerUsers.clear();
                dropsByItem.clear();
                inventorySnapshotPending = true;
                inventorySnapshotFailures = 0;
                inventorySnapshotRetryAt = 0;
                resetSkillWorld();
            }

            send({
                type: 'restart-response',
                accepted: accepted,
                source: responseResultAddress.toString()
            });
        }
    });
}

function readWideString(address) {
    return address.isNull() ? '' : (address.readUtf16String() || '');
}

function usableName(value) {
    return value && value.toLocaleLowerCase() !== 'none';
}

function readIdentity(user) {
    const npcId = npcIdsByUser.get(user.toString());
    if (npcId !== undefined) {
        try {
            const npcName = readWideString(getNpcName(gameData, npcId));
            if (usableName(npcName)) {
                return { name: npcName, npcId: npcId };
            }
        } catch (error) {
        }
    }

    for (const getter of userNameGetters) {
        try {
            const name = readWideString(getter(user));
            if (usableName(name)) {
                return { name: name, npcId: npcId ?? null };
            }
        } catch (error) {
        }
    }

    return { name: '', npcId: npcId ?? null };
}

function isMainUser(user) {
    if (user.isNull()) {
        return false;
    }

    if (!playerUser.isNull()) {
        return user.equals(playerUser);
    }

    try {
        return isMe(user) !== 0;
    } catch (error) {
        return false;
    }
}

function adoptMainUser(user) {
    if (user.isNull()) {
        return false;
    }

    const changed = playerUser.isNull() || !user.equals(playerUser);
    playerUser = user;
    if (changed) {
        incomingAttackTimes.clear();
    }

    if (changed || !usableName(player.name)) {
        player.name = readIdentity(user).name;
    }

    return true;
}

function discoverMainUser(user) {
    if (user.isNull()) {
        return false;
    }

    try {
        if (isMe(user) === 0) {
            return false;
        }
    } catch (error) {
        return false;
    }

    return adoptMainUser(user);
}

function rememberMainUser(user) {
    if (!isMainUser(user)) {
        return false;
    }

    if (playerUser.isNull()) {
        adoptMainUser(user);
    }

    return true;
}

function refreshLocalObjects() {
    try {
        if (gameEngineAddress.isNull()) {
            return false;
        }

        const gameEngine = gameEngineAddress.readPointer();
        if (gameEngine.isNull()) {
            return false;
        }

        const pawn = getMyPawn(gameEngine);
        if (pawn.isNull()) {
            return false;
        }

        const user = getSelfUser(pawn);
        if (!user.isNull()) {
            adoptMainUser(user);
        }

        player.position = readVector(pawn.add(config.movementPawnLocationOffset));
        player.rangedWeapon = isRangedWeapon(pawn) !== 0;
        player.combatBusy = isAttacking(pawn) !== 0 || isAttackIntended(pawn) !== 0 || Date.now() < localSkillBusyUntil;

        return true;
    } catch (error) {
        return false;
    }
}

function emitPlayer(reason, destination) {
    send({
        type: 'player-update',
        reason: reason,
        user: playerUser.toString(),
        name: player.name,
        position: player.position,
        hp: player.hp,
        maxHp: player.maxHp,
        mp: player.mp,
        maxMp: player.maxMp,
        level: player.level,
        experience: player.experience,
        target: player.target,
        rangedWeapon: player.rangedWeapon,
        combatBusy: player.combatBusy,
        state: player.dead ? 'dead' : player.state,
        ...(destination === undefined ? {} : { destination: destination })
    });

    publishedPlayerPosition = { ...player.position };
    publishedRangedWeapon = player.rangedWeapon;
    publishedCombatBusy = player.combatBusy;
}

function samplePlayerPosition() {
    if (!refreshLocalObjects()) {
        return;
    }

    if (
        publishedPlayerPosition === null ||
        Math.abs(player.position.x - publishedPlayerPosition.x) >= 1 ||
        Math.abs(player.position.y - publishedPlayerPosition.y) >= 1 ||
        Math.abs(player.position.z - publishedPlayerPosition.z) >= 1
    ) {
        emitPlayer('position');
    } else if (publishedRangedWeapon !== player.rangedWeapon) {
        emitPlayer('weapon-change');
    } else if (publishedCombatBusy !== player.combatBusy) {
        emitPlayer('combat-state');
    }
}

function readDisplayedTarget() {
    if (consoleWindowAddress.isNull()) {
        return ptr(0);
    }

    const window = consoleWindowAddress.readPointer();
    if (window.isNull()) {
        return ptr(0);
    }

    if (getDisplayedTarget === null) {
        const getter = window.readPointer().add(config.displayedTargetVtableOffset).readPointer();
        getDisplayedTarget = new NativeFunction(getter, 'pointer', ['pointer'], 'thiscall');
    }

    return getDisplayedTarget(window);
}

function readTargetHealth() {
    const target = currentTarget;
    const identity = target.toString();
    if (!npcIdsByUser.has(identity) || deadNpcUsers.has(identity) || !readDisplayedTarget().equals(target)) {
        return null;
    }

    const hp = target.add(config.targetHpOffset).readS32();
    const maxHp = target.add(config.targetMaxHpOffset).readS32();

    return maxHp > 0 && hp >= 0 && hp <= maxHp ? { hp, maxHp } : null;
}

function sampleTargetHealth() {
    if (player.target === null) {
        return false;
    }

    const health = readTargetHealth();
    const hp = health?.hp ?? null;
    const maxHp = health?.maxHp ?? null;
    const changed = player.target.hp !== hp || player.target.maxHp !== maxHp;
    player.target.hp = hp;
    player.target.maxHp = maxHp;

    return changed;
}

function emitNpcPosition(user, position) {
    const identity = user.toString();
    if (npcIdsByUser.has(identity)) {
        const location = npcLocationsByUser.get(identity);
        if (location !== undefined) {
            location.position = position;
        }

        send({
            type: 'npc-position',
            user: identity,
            position: position
        });
    }
}

function readDrop(item, position, source) {
    if (item.isNull()) {
        return null;
    }

    return {
        item: item.toString(),
        objectId: item.readU32(),
        itemId: item.add(4).readU32(),
        count: item.add(12).readU32(),
        position: position,
        source: source.isNull() ? null : source.toString()
    };
}

function emitDrop(item, position, source) {
    const drop = readDrop(item, position, source);
    if (drop === null || drop.objectId === 0 || drop.itemId === 0 || drop.count === 0) {
        return;
    }

    const previous = dropsByItem.get(drop.item);
    if (drop.source === null && previous !== undefined) {
        drop.source = previous.source;
    }

    dropsByItem.set(drop.item, drop);
    send({ type: 'drop-info', ...drop });
}

function squaredDistance(left, right) {
    const x = left.x - right.x;
    const y = left.y - right.y;
    const z = left.z - right.z;

    return x * x + y * y + z * z;
}

function recentlyDeletedDrop(position) {
    const cutoff = Date.now() - config.deletedDropLifetimeMs;
    recentlyDeletedDrops = recentlyDeletedDrops.filter((entry) => entry.deletedAt >= cutoff);

    let closest = null;
    for (const entry of recentlyDeletedDrops) {
        const distance = squaredDistance(entry.position, position);
        if (distance <= config.pickupMatchDistanceSquared && (closest === null || distance < closest.distance)) {
            closest = { drop: entry, distance: distance };
        }
    }

    if (closest === null) {
        return null;
    }

    recentlyDeletedDrops = recentlyDeletedDrops.filter(
        (entry) => entry.objectId !== closest.drop.objectId
    );

    return closest.drop;
}

function hookPairStat(engine, exportName) {
    Interceptor.attach(engine.getExportByName(exportName), {
        onEnter(args) {
            let user = ptr(args[0]);
            if (!rememberMainUser(user)) {
                user = ptr(args[1]);
            }

            if (!rememberMainUser(user)) {
                return;
            }

            queuePlayerInfo();
        }
    });
}

function hookMaximumStat(engine, exportName) {
    Interceptor.attach(engine.getExportByName(exportName), {
        onEnter(args) {
            if (!rememberMainUser(ptr(args[0]))) {
                return;
            }

            queuePlayerInfo();
        }
    });
}

function findReflectedFunction(key, candidates) {
    if (reflectedFunctions.has(key)) {
        return reflectedFunctions.get(key);
    }

    const functionClass = getUFunctionClass();
    for (const candidate of candidates) {
        const name = Memory.allocUtf16String(candidate);
        let result = staticFindObject(functionClass, ptr(0), name, 1, 0);
        if (result.isNull()) {
            result = staticFindObject(functionClass, ptr('0xffffffff'), name, 1, 0);
        }

        if (!result.isNull()) {
            reflectedFunctions.set(key, result);

            return result;
        }
    }

    return ptr(0);
}

function findUiScript() {
    for (const candidate of config.uiScriptObjectNames) {
        const name = Memory.allocUtf16String(candidate);
        const result = staticFindObject(ptr(0), ptr('0xffffffff'), name, 1, 0);
        if (!result.isNull()) {
            return result;
        }
    }

    return ptr(0);
}

function dispatchReflected(key, candidates, prepareParameters, parameterSize = 64) {
    if (uiScript.isNull()) {
        uiScript = findUiScript();
    }

    if (uiScript.isNull()) {
        throw new Error('The client UUIScript instance could not be resolved.');
    }

    const targetFunction = findReflectedFunction(key, candidates);
    if (targetFunction.isNull()) {
        throw new Error('The client ' + key + ' function could not be resolved.');
    }

    const parameters = Memory.alloc(parameterSize);
    const result = Memory.alloc(64);
    parameters.writeByteArray(new Uint8Array(parameterSize));
    result.writeByteArray(new Uint8Array(64));

    if (prepareParameters !== null) {
        prepareParameters(parameters);
    }

    processEvent(uiScript, targetFunction, parameters, result);

    return { parameters: parameters, result: result };
}

function dispatchAction(actionId) {
    dispatchReflected('DoAction', config.doActionFunctionNames, (parameters) => {
        parameters.writeS32(actionId);
    });
}

function queryInventoryCount(itemId) {
    const buffers = dispatchReflected(
        'GetInventoryItemCount',
        config.inventoryCountFunctionNames,
        (parameters) => parameters.writeS32(itemId)
    );

    return buffers.parameters.add(config.inventoryCountReturnOffset).readU32();
}

function queryPlayerInfo() {
    const buffers = dispatchReflected(
        'GetPlayerInfo',
        config.playerInfoFunctionNames,
        null,
        config.playerInfoParameterSize
    );
    const info = {
        level: buffers.parameters.add(config.playerInfoLevelOffset).readU32(),
        hp: buffers.parameters.add(config.playerInfoHpOffset).readU32(),
        maxHp: buffers.parameters.add(config.playerInfoMaxHpOffset).readU32(),
        mp: buffers.parameters.add(config.playerInfoMpOffset).readU32(),
        maxMp: buffers.parameters.add(config.playerInfoMaxMpOffset).readU32()
    };
    if (info.level < 1 || info.level > config.maximumPlayerLevel) {
        throw new Error('GetPlayerInfo returned an invalid player level: ' + info.level + '.');
    }

    if (info.maxHp < 1 || info.hp > info.maxHp) {
        throw new Error('GetPlayerInfo returned invalid HP: ' + info.hp + '/' + info.maxHp + '.');
    }

    if (info.maxMp < 1 || info.mp > info.maxMp) {
        throw new Error('GetPlayerInfo returned invalid MP: ' + info.mp + '/' + info.maxMp + '.');
    }

    return info;
}

function queueCommand(command) {
    command.worldGeneration = worldGeneration;
    command.earliestControllerTick = controllerTickNumber + 1;
    commands.push(command);
}

function queuePlayerInfo() {
    if (playerInfoQueued || uiScript.isNull() || !worldReady) {
        return;
    }

    playerInfoQueued = true;
    queueCommand({
        name: 'player-info',
        args: [],
        resolve(info) {
            playerInfoQueued = false;
            player.level = info.level;
            player.hp = info.hp;
            player.maxHp = info.maxHp;
            player.mp = info.mp;
            player.maxMp = info.maxMp;

            if (playerDeathPending) {
                playerDeathPending = false;
                player.dead = info.hp === 0;

                if (player.dead) {
                    incomingAttackTimes.clear();
                    emitPlayer('die');
                } else {
                    send({ type: 'player-die-ignored', hp: info.hp, maxHp: info.maxHp });
                }

                return;
            }

            emitPlayer('player-info');
        },
        reject(error) {
            playerInfoQueued = false;
            playerDeathPending = false;
            if (worldReady) {
                reportError('player info', error);
            }
        }
    });
}

function scheduleInventoryCount(itemId) {
    const generation = worldGeneration;
    // The pickup event can arrive before the native inventory updates.
    for (const delay of config.inventoryCountRefreshDelaysMs) {
        setTimeout(() => {
            if (generation !== worldGeneration) {
                return;
            }

            queueCommand({
                name: 'inventory-count',
                args: [itemId],
                resolve(count) {
                    send({ type: 'inventory-count', itemId: itemId, count: count });
                },
                reject(error) {
                    send({ type: 'inventory-refresh-error', itemId: itemId, message: String(error) });
                }
            });
        }, delay);
    }
}

function emitInventorySnapshot() {
    const manager = inventoryManagerAddress.readPointer();
    if (manager.isNull()) {
        throw new Error('The native inventory manager is not ready.');
    }

    const controller = manager.add(config.inventoryControllerOffset).readPointer();
    if (controller.isNull()) {
        throw new Error('The native inventory controller is not ready.');
    }

    const seen = new Set();
    const items = [];
    for (const category of config.inventoryCategories) {
        const container = getInventoryContainer(controller, category);
        if (container.isNull()) {
            continue;
        }

        const data = container.readPointer();
        const count = container.add(4).readS32();
        if (count < 0 || count > config.maximumInventoryItems || (count > 0 && data.isNull())) {
            throw new Error('The native inventory category ' + category + ' is invalid.');
        }

        for (let index = 0; index < count; index += 1) {
            const item = data.add(index * Process.pointerSize).readPointer();
            if (item.isNull()) {
                continue;
            }

            const objectId = item.add(config.inventoryObjectIdOffset).readU32();
            const itemId = item.add(config.inventoryItemIdOffset).readU32();
            const quantity = item.add(config.inventoryItemCountOffset).readU32();
            if (objectId === 0 || itemId === 0 || quantity === 0 || seen.has(objectId)) {
                continue;
            }

            seen.add(objectId);
            items.push({ objectId: objectId, itemId: itemId, count: quantity });
        }
    }

    send({ type: 'inventory-snapshot', items: items });
}

function queryGroundHeight(x, y, nearZ) {
    const game = gameEngineAddress.readPointer();
    if (game.isNull()) {
        return null;
    }

    const pawn = getMyPawn(game);
    const level = getMasterLevel(game);
    if (pawn.isNull() || level.isNull()) {
        return null;
    }

    const hit = Memory.alloc(0x30);
    const start = Memory.alloc(12);
    const end = Memory.alloc(12);
    const extent = Memory.alloc(12);
    for (const vector of [start, end]) {
        vector.writeFloat(x);
        vector.add(4).writeFloat(y);
    }

    extent.writeByteArray(new Uint8Array(12));

    // Prefer a surface near the starting floor before checking a steeper slope.
    for (const range of [64, 160]) {
        start.add(8).writeFloat(nearZ + range);
        end.add(8).writeFloat(nearZ - range);
        // This build takes End before Start and returns zero on a blocking hit.
        const clear = groundLineCheck(level, hit, pawn, end, start, 4, extent);
        if (clear !== 0 || hit.add(4).readPointer().isNull()) {
            continue;
        }

        const z = hit.add(0x10).readFloat();
        const normalZ = hit.add(0x1c).readFloat();
        if (Number.isFinite(z) && Math.abs(z - nearZ) <= range && normalZ > 0) {
            return z;
        }
    }

    return null;
}

function readMovementLevel(actor) {
    if (actor.isNull()) {
        return ptr(0);
    }

    try {
        return actor.add(config.movementPawnLevelOffset).readPointer();
    } catch (error) {
        return ptr(0);
    }
}

function refreshMovementActor(reason) {
    if (!movementCalibrationLearned) {
        return false;
    }

    const game = gameEngineAddress.readPointer();
    if (game.isNull()) {
        return false;
    }

    const actor = getMyPawn(game);
    if (actor.isNull()) {
        return false;
    }

    let level = readMovementLevel(actor);
    if (level.isNull()) {
        level = getMasterLevel(game);
    }

    if (level.isNull()) {
        return false;
    }

    const previousActor = movementActor;
    movementActor = actor;
    send({
        type: 'movement-calibrated',
        actor: movementActor.toString(),
        previousActor: previousActor.toString(),
        reason: reason
    });

    return true;
}

function resolveMovementContext() {
    if (movementActor.isNull()) {
        throw new Error('Movement calibration is missing. Click nearby ground in the client once.');
    }

    let actor = movementActor;
    let level = readMovementLevel(actor);
    if (!level.isNull()) {
        return { actor: actor, level: level };
    }

    const game = gameEngineAddress.readPointer();
    if (game.isNull()) {
        throw new Error('The C1 game engine is not ready to refresh its movement actor.');
    }

    const currentActor = getMyPawn(game);
    if (currentActor.isNull()) {
        throw new Error('The C1 movement actor changed, but the current pawn is not ready.');
    }

    level = readMovementLevel(currentActor);
    if (level.isNull()) {
        level = getMasterLevel(game);
    }

    if (level.isNull()) {
        throw new Error('The current C1 movement actor has no usable level.');
    }

    const previousActor = movementActor;
    movementActor = currentActor;
    movementCalibrationLearned = true;
    send({
        type: 'movement-calibrated',
        actor: movementActor.toString(),
        previousActor: previousActor.toString(),
        reason: 'pawn-transition'
    });

    return { actor: movementActor, level: level };
}

function dispatchMovement(destination) {
    const clientState = clientStateAddress.readPointer();
    if (clientState.isNull()) {
        throw new Error('The C1 client state is not ready for movement.');
    }

    const requestInterface = clientState.add(config.requestInterfaceOffset).readPointer();
    if (requestInterface.isNull()) {
        throw new Error('The C1 movement request interface is not ready.');
    }

    const movement = resolveMovementContext();
    const origin = readVector(movement.actor.add(config.movementPawnLocationOffset));

    const target = destination === null
        ? { x: origin.x + 1, y: origin.y, z: origin.z }
        : destination;

    withClientFocus(() => {
        writeVector(clientState.add(config.manualMovementTargetOffset), target);

        movementRequest(
            requestInterface,
            movement.actor,
            target.x,
            target.y,
            target.z,
            origin.x,
            origin.y,
            origin.z,
            movement.level,
            0,
            0,
            0
        );

        const clientStateVtable = clientState.readPointer();
        if (clientStateVtable.isNull()) {
            throw new Error('The C1 client state has no movement completion vtable.');
        }

        const postMovementAddress = clientStateVtable
            .add(config.manualMovementPostVtableOffset)
            .readPointer();
        if (postMovementAddress.isNull()) {
            throw new Error('The C1 manual movement completion method is not ready.');
        }

        const postMovement = new NativeFunction(
            postMovementAddress,
            'int',
            ['pointer', 'int32'],
            'thiscall'
        );
        postMovement(clientState, 1);
        clientState.add(config.manualMovementStateOffset).writeU32(1);
    });

    return origin;
}

function canFightTarget(expectedTarget, now) {
    const target = expectedTarget.toString();
    if (!currentTarget.equals(expectedTarget) || !npcIdsByUser.has(target) || deadNpcUsers.has(target)) {
        return false;
    }

    const cutoff = now - config.attackObservationWindowMs;

    return !(otherPlayerAttackTimes.get(target) > cutoff) || incomingAttackTimes.get(target) > cutoff;
}

function hasRecentAttacker() {
    const cutoff = Date.now() - config.attackObservationWindowMs;
    for (const attackedAt of incomingAttackTimes.values()) {
        if (attackedAt > cutoff) {
            return true;
        }
    }

    return false;
}

function isCrowdedTarget(target, limit, now) {
    const [radius, count, zTolerance, ...npcIds] = limit;
    if (npcIds.length === 0) {
        return false;
    }

    const targetUser = target.toString();
    const targetLocation = npcLocationsByUser.get(targetUser);
    if (targetLocation === undefined || incomingAttackTimes.get(targetUser) > now - config.attackObservationWindowMs) {
        return false;
    }

    const origin = targetLocation.position;
    let neighbors = 0;
    for (const [user, location] of npcLocationsByUser) {
        const position = location.position;
        if (user !== targetUser && location.attackable && !deadNpcUsers.has(user) &&
            npcIds.includes(npcIdsByUser.get(user)) && Math.abs(position.z - origin.z) <= zTolerance &&
            Math.hypot(position.x - origin.x, position.y - origin.y) <= radius) {
            neighbors += 1;
            if (neighbors >= count) {
                return true;
            }
        }
    }

    return false;
}

function dispatchCommand(command) {
    if (command.name === 'reenter') {
        if (worldReady || selectedCharacterIndex === null) {
            return false;
        }

        dispatchReflected('RequestCharacterSelect', config.characterSelectFunctionNames, (parameters) => {
            parameters.writeS32(selectedCharacterIndex);
        });
        send({
            type: 'character-reenter-dispatched',
            commandId: command.requestId,
            characterIndex: selectedCharacterIndex
        });

        return;
    }

    if (command.name === 'select') {
        const target = ptr(command.args[0]);
        if (!npcIdsByUser.has(target.toString())) {
            return false;
        }

        const objectId = target.add(config.userObjectIdOffset).readU32();
        dispatchReflected('RequestTargetUser', config.targetUserFunctionNames, (parameters) => {
            parameters.writeU32(objectId);
        });
        send({ type: 'target-select-dispatched', commandId: command.requestId, target: target.toString(), objectId });

        return;
    }

    if (command.name === 'cancel') {
        dispatchReflected('RequestTargetCancel', config.targetCancelFunctionNames, null);

        return;
    }

    if (command.name === 'refresh-input-context') {
        if (refreshInputContext === null) {
            return false;
        }

        return refreshInputContext(command.args[0]);
    }

    if (command.name === 'report-action-stall') {
        send({
            type: 'client-action-stalled',
            selectionFailures: command.args[0],
            recoveryAttempts: command.args[1]
        });

        return true;
    }

    if (command.name === 'restart') {
        dispatchReflected('ExecRestart', config.restartFunctionNames, null);
        send({ type: 'restart-dispatched', commandId: command.requestId });

        return;
    }

    if (command.name === 'attack') {
        const expectedTarget = ptr(command.args[0]);
        const now = Date.now();
        if (!canFightTarget(expectedTarget, now) || pendingSkillCast !== null || now < localSkillBusyUntil) {
            return false;
        }

        if (isCrowdedTarget(expectedTarget, command.args.slice(1), now)) {
            return false;
        }

        const objectId = expectedTarget.add(config.userObjectIdOffset).readU32();
        const clientState = clientStateAddress.readPointer();
        if (clientState.isNull()) {
            throw new Error('The C1 client state is not ready for attack.');
        }

        const requestInterface = clientState.add(config.requestInterfaceOffset).readPointer();
        if (requestInterface.isNull()) {
            throw new Error('The C1 action request interface is not ready.');
        }

        if (!refreshLocalObjects()) {
            throw new Error('The C1 player pawn is not ready for attack.');
        }

        // A new automatic shot may have started while the request was queued.
        if (Date.now() < bowAttackReadyAt) {
            return false;
        }

        const location = Memory.alloc(12);
        location.writeFloat(player.position.x);
        location.add(4).writeFloat(player.position.y);
        location.add(8).writeFloat(player.position.z);
        if (command.requestId !== undefined) {
            send({ type: 'attack-dispatched', commandId: command.requestId });
        }

        actionRequest(requestInterface, objectId, location, 0);

        return;
    }

    if (command.name === 'cast-skill') {
        return dispatchSkillCast(command);
    }

    if (command.name === 'select-self') {
        return dispatchSelfSelection();
    }

    if (command.name === 'probe-self-selection') {
        return dispatchSelfSelection(true);
    }

    if (command.name === 'cast-buff') {
        return dispatchSkillCast(command, true);
    }

    if (command.name === 'pickup') {
        dispatchAction(5);
        send({ type: 'pickup-dispatched' });

        return;
    }

    if (command.name === 'stance') {
        const requestedSitting = command.args[0] === 0;
        if (requestedSitting && hasRecentAttacker()) {
            return false;
        }

        if (player.sitting !== requestedSitting) {
            dispatchAction(0);
        }

        return;
    }

    if (command.name === 'move') {
        const destination = { x: command.args[0], y: command.args[1], z: command.args[2] };
        const origin = dispatchMovement(destination);
        send({ type: 'move-dispatched', commandId: command.requestId, origin: origin, destination: destination });

        return;
    }

    if (command.name === 'ground-height') {
        return queryGroundHeight(...command.args);
    }

    if (command.name === 'stop') {
        dispatchMovement(null);

        return;
    }

    if (command.name === 'inventory-count') {
        return queryInventoryCount(command.args[0]);
    }

    if (command.name === 'player-info') {
        return queryPlayerInfo();
    }

    throw new Error('Unsupported native command: ' + command.name);
}

function dispatchNextCommand() {
    if (commands.length === 0) {
        return;
    }

    const command = commands[0];
    const lobbyCommand = command.name === 'reenter';
    if (command.expiresAt <= Date.now()) {
        commands.shift();
        command.reject(new Error('The queued C1 command expired.'));

        return;
    }

    if (command.worldGeneration !== worldGeneration) {
        commands.shift();
        command.reject(new Error('The queued command belongs to a stale C1 world.'));

        return;
    }

    if (!worldReady && !lobbyCommand) {
        return;
    }

    if (!lobbyCommand && controllerTickNumber < command.earliestControllerTick) {
        return;
    }

    commands.shift();
    try {
        const result = focusSensitiveCommands.has(command.name)
            ? withClientFocus(() => dispatchCommand(command))
            : dispatchCommand(command);
        command.resolve(result === undefined ? true : result);
    } catch (error) {
        command.reject(error instanceof Error ? error : new Error(String(error)));
    }
}

__SKILL_AGENT__

function tryInstall() {
    if (installed) {
        return;
    }

    let core;
    let engine;
    let nwindow;
    let winDrv;
    try {
        core = Process.getModuleByName('Core.dll');
        engine = Process.getModuleByName('Engine.dll');
        nwindow = Process.getModuleByName('NWindow.dll');
        winDrv = Process.getModuleByName('WinDrv.dll');
    } catch (error) {
        return;
    }

    if (Process.arch !== 'ia32') {
        reportError('architecture', 'Expected ia32, found ' + Process.arch);
        clearInterval(installTimer);

        return;
    }

    try {
        isMe = new NativeFunction(engine.getExportByName(config.isMe), 'int', ['pointer'], 'thiscall');
        getMyPawn = new NativeFunction(
            engine.getExportByName(config.getMyPawn),
            'pointer',
            ['pointer'],
            'thiscall'
        );
        getMasterLevel = new NativeFunction(engine.getExportByName(config.getMasterLevel),
                                           'pointer', ['pointer'], 'thiscall');
        groundLineCheck = new NativeFunction(
            engine.getExportByName(config.groundLineCheck),
            'int', ['pointer', 'pointer', 'pointer', 'pointer', 'pointer', 'uint32', 'pointer'], 'thiscall'
        );
        getSelfUser = new NativeFunction(
            engine.getExportByName(config.getSelfUser),
            'pointer',
            ['pointer'],
            'thiscall'
        );
        isRangedWeapon = new NativeFunction(engine.getExportByName(config.isRangedWeapon), 'int', ['pointer'], 'thiscall');
        isAttacking = new NativeFunction(engine.getExportByName(config.isAttacking), 'int', ['pointer'], 'thiscall');
        isAttackIntended = new NativeFunction(
            engine.getExportByName(config.isAttackIntended), 'int', ['pointer'], 'thiscall'
        );
        gameEngineAddress = engine.getExportByName(config.gameEngine);
        userNameGetters = config.userNames.map((name) =>
            new NativeFunction(engine.getExportByName(name), 'pointer', ['pointer'], 'thiscall')
        );
        gameData = engine.getExportByName(config.gameData);
        getNpcName = new NativeFunction(
            engine.getExportByName(config.getNpcName),
            'pointer',
            ['pointer', 'int'],
            'thiscall'
        );
        getUFunctionClass = new NativeFunction(
            core.getExportByName(config.uFunctionStaticClass),
            'pointer',
            [],
            'default'
        );
        staticFindObject = new NativeFunction(
            core.getExportByName(config.staticFindObject),
            'pointer',
            ['pointer', 'pointer', 'pointer', 'int', 'int'],
            'default'
        );
        processEvent = new NativeFunction(
            core.getExportByName(config.processEvent),
            'void',
            ['pointer', 'pointer', 'pointer', 'pointer'],
            'thiscall'
        );
        getInventoryContainer = new NativeFunction(
            nwindow.base.add(config.getInventoryContainerRva),
            'pointer',
            ['pointer', 'int'],
            'thiscall'
        );
        inventoryManagerAddress = nwindow.base.add(config.inventoryManagerGlobalRva);
        if (refreshLocalObjects()) {
            worldGeneration += 1;
            worldReady = true;
            emitPlayer('pawn-ready');
        }

        uiScript = findUiScript();
        if (!uiScript.isNull()) {
            send({ type: 'ui-ready', uiScript: uiScript.toString(), source: 'object-lookup' });
            queuePlayerInfo();
        }
    } catch (error) {
        reportError('resolve accessors', error);
        clearInterval(installTimer);

        return;
    }

    Interceptor.attach(engine.getExportByName(config.getNpcExtraData), {
        onEnter(args) {
            const user = ptr(this.context.ecx);
            const npcId = args[0].toInt32();
            if (!user.isNull() && npcId > 0) {
                npcIdsByUser.set(user.toString(), npcId);
            }
        }
    });

    const onNpcInfoAddress = engine.getExportByName(config.onNpcInfo);
    Interceptor.attach(onNpcInfoAddress, {
        onEnter(args) {
            this.user = ptr(args[0]);
            this.position = readVector(ptr(args[1]));
            this.heading = args[2].toInt32();
        },
        onLeave() {
            const identity = readIdentity(this.user);
            const user = this.user.toString();
            const attackable = this.user.add(config.userAttackableOffset).readU32() !== 0;
            if (identity.npcId > 0) {
                playerUsers.delete(user);
                npcIdsByUser.set(user, identity.npcId);
                deadNpcUsers.delete(user);
                npcLocationsByUser.set(user, { position: this.position, attackable });
            }

            send({
                type: 'npc-info',
                user: user,
                name: identity.name,
                npcId: identity.npcId,
                attackable: attackable,
                position: this.position,
                heading: this.heading
            });
        }
    });

    Interceptor.attach(engine.getExportByName(config.onCharInfo), {
        onEnter(args) {
            const user = ptr(args[0]);
            if (!user.isNull()) {
                const identity = user.toString();
                playerUsers.add(identity);
                npcIdsByUser.delete(identity);
                npcLocationsByUser.delete(identity);
                deadNpcUsers.delete(identity);
                incomingAttackTimes.delete(identity);
                otherPlayerAttackTimes.delete(identity);
            }
        }
    });

    const onUserInfoAddress = engine.getExportByName(config.onUserInfo);
    Interceptor.attach(onUserInfoAddress, {
        onEnter(args) {
            this.user = ptr(args[0]);
            this.position = readVector(ptr(args[1]));
        },
        onLeave() {
            if (!discoverMainUser(this.user)) {
                return;
            }

            if (!worldReady) {
                worldGeneration += 1;
                worldReady = true;
            }

            refreshLocalObjects();
            refreshMovementActor('world-entry');
            player.position = this.position;
            player.name = readIdentity(this.user).name;
            emitPlayer('user-info');
            queuePlayerInfo();
        }
    });

    Interceptor.attach(engine.getExportByName(config.deleteUser), {
        onEnter(args) {
            const user = ptr(args[0]);
            const identity = user.toString();
            playerUsers.delete(identity);
            if (!npcIdsByUser.delete(identity)) {
                return;
            }

            npcLocationsByUser.delete(identity);
            deadNpcUsers.delete(identity);
            incomingAttackTimes.delete(identity);
            otherPlayerAttackTimes.delete(identity);
            if (user.equals(currentTarget)) {
                currentTarget = ptr(0);
                player.target = null;
            }

            send({ type: 'npc-delete', user: user.toString() });
        }
    });

    Interceptor.attach(engine.getExportByName(config.changeWaitType), {
        onEnter(args) {
            const waitType = args[1].toInt32();
            if ((waitType === 0 || waitType === 1) && isMainUser(ptr(args[0]))) {
                player.sitting = waitType === 0;
                send({ type: 'stance', sitting: player.sitting });
            }
        }
    });

    Interceptor.attach(engine.getExportByName(config.validateLocation), {
        onEnter(args) {
            const user = ptr(args[0]);
            const position = readVector(ptr(args[2]));
            if (!rememberMainUser(user)) {
                emitNpcPosition(user, position);

                return;
            }

            player.position = position;
            emitPlayer('position');
        }
    });

    hookPairStat(engine, config.hpUpdate);
    hookMaximumStat(engine, config.maxHpUpdate);
    hookPairStat(engine, config.mpUpdate);
    hookMaximumStat(engine, config.maxMpUpdate);

    Interceptor.attach(engine.getExportByName(config.expUpdate), {
        onEnter(args) {
            if (isMainUser(ptr(args[0]))) {
                player.experience = combineUnsignedInt64(args[1].toUInt32(), args[2].toUInt32());
                send({ type: 'experience-update', experience: player.experience });
                queuePlayerInfo();
            }
        }
    });

    Interceptor.attach(engine.getExportByName(config.targetSelected), {
        onEnter(args) {
            const target = ptr(args[1]);
            if (target.isNull()) {
                return;
            }

            this.target = target;
            currentTarget = target;
            const identity = readIdentity(target);
            if (identity.npcId > 0) {
                npcIdsByUser.set(target.toString(), identity.npcId);
            }

            player.target = {
                user: target.toString(),
                name: identity.name,
                npcId: identity.npcId,
                attackable: target.add(config.userAttackableOffset).readU32() !== 0
            };
        },
        onLeave() {
            if (this.target !== undefined && this.target.equals(currentTarget)) {
                sampleTargetHealth();
                emitPlayer('target-selected');
            }
        }
    });

    Interceptor.attach(engine.getExportByName(config.targetUnselected), {
        onEnter(args) {
            const user = ptr(args[0]);
            if (!currentTarget.isNull() && !user.isNull() && !currentTarget.equals(user) && !isMainUser(user)) {
                send({
                    type: 'target-unselected-ignored',
                    user: user.toString(),
                    currentTarget: currentTarget.toString()
                });

                return;
            }

            currentTarget = ptr(0);
            player.target = null;
            emitPlayer('target-unselected');
        }
    });

    Interceptor.attach(engine.getExportByName(config.attackStart), {
        onEnter(args) {
            if (isMainUser(ptr(args[0]))) {
                player.state = 'attacking';
                emitPlayer('attack-start');
            }
        }
    });

    Interceptor.attach(engine.getExportByName(config.attackStop), {
        onEnter(args) {
            if (isMainUser(ptr(args[0]))) {
                player.state = 'idle';
                emitPlayer('attack-stop');
            }
        }
    });

    Interceptor.attach(engine.getExportByName(config.attackCanceled), {
        onEnter(args) {
            if (isMainUser(ptr(args[0])) && !currentTarget.isNull() && refreshLocalObjects() && player.rangedWeapon) {
                send({ type: 'attack-canceled', target: currentTarget.toString() });
            }
        }
    });

    Interceptor.attach(engine.getExportByName(config.attackWithTarget), {
        onEnter(args) {
            const attackerUser = ptr(args[0]);
            const attacker = attackerUser.toString();
            const target = ptr(args[1]);
            const targetId = target.toString();
            const incoming = npcIdsByUser.has(attacker) && isMainUser(target);
            if (!incoming && !npcIdsByUser.has(targetId)) {
                return;
            }

            const otherPlayer = !attackerUser.isNull() && !isMainUser(attackerUser) &&
                                !npcIdsByUser.has(attacker);
            if (incoming) {
                incomingAttackTimes.set(attacker, Date.now());
            } else if (otherPlayer) {
                otherPlayerAttackTimes.set(targetId, Date.now());
            }

            send({
                type: incoming ? 'incoming-attack' : 'attack-hit',
                attacker: attacker,
                target: targetId,
                otherPlayer: otherPlayer,
                hit: args[2].toInt32() > 0 && (args[3].toUInt32() & 0x80) === 0
            });
        }
    });

    const setupGaugeAddress = engine.getExportByName(config.setupGauge);
    const paramStackTopAddress = core.getExportByName(config.paramStackTop);
    // OnSetupGaugePacket destructively pops its decoded fields from L2ParamStack.
    // Capture those return values while that callback is active instead of
    // reading or modifying the packet stack ourselves.
    Interceptor.attach(paramStackTopAddress, {
        onEnter() {
            this.gaugeThreadId = Process.getCurrentThreadId();
            this.captureGaugeValue = setupGaugeCalls.has(this.gaugeThreadId);
        },
        onLeave(result) {
            if (!this.captureGaugeValue) {
                return;
            }

            const call = setupGaugeCalls.get(this.gaugeThreadId);
            if (call !== undefined) {
                call.values.push(result.toUInt32());
            }
        }
    });

    Interceptor.attach(setupGaugeAddress, {
        onEnter() {
            this.gaugeThreadId = Process.getCurrentThreadId();
            setupGaugeCalls.set(this.gaugeThreadId, { values: [] });
        },
        onLeave() {
            const call = setupGaugeCalls.get(this.gaugeThreadId);
            setupGaugeCalls.delete(this.gaugeThreadId);
            if (call === undefined || call.values.length < 4 || playerUser.isNull()) {
                return;
            }

            const objectId = call.values[0];
            const gaugeType = call.values[1];
            // Fields 2 and 3 are the current and maximum gauge durations. Bow
            // attacks start with both set to the full authoritative cooldown.
            const durationMs = call.values[3];
            const playerObjectId = playerUser.add(config.userObjectIdOffset).readU32();
            if (
                objectId !== playerObjectId ||
                gaugeType !== config.bowAttackGaugeType ||
                durationMs <= 0 ||
                durationMs > config.maximumAttackCooldownMs
            ) {
                return;
            }

            bowAttackReadyAt = Date.now() + durationMs;
            send({
                type: 'attack-cooldown',
                objectId: objectId,
                target: currentTarget.toString(),
                durationMs: durationMs
            });
        }
    });

    Interceptor.attach(engine.getExportByName(config.moveStart), {
        onEnter(args) {
            const user = ptr(args[0]);
            const origin = readVector(ptr(args[2]));
            if (rememberMainUser(user)) {
                player.position = origin;
                player.state = 'moving';
                emitPlayer('move-start', readVector(ptr(args[1])));
            } else {
                emitNpcPosition(user, origin);
            }
        }
    });

    Interceptor.attach(engine.getExportByName(config.moveStop), {
        onEnter(args) {
            const user = ptr(args[0]);
            const position = readVector(ptr(this.context.esp).add(8));
            if (rememberMainUser(user)) {
                player.position = position;
                player.state = 'idle';
                emitPlayer('move-stop');
            } else {
                emitNpcPosition(user, position);
            }
        }
    });

    Interceptor.attach(engine.getExportByName(config.dropItem), {
        onEnter(args) {
            const position = readVector(ptr(this.context.esp).add(12));
            emitDrop(ptr(args[1]), position, ptr(args[0]));
        }
    });

    Interceptor.attach(engine.getExportByName(config.spawnItem), {
        onEnter(args) {
            const position = readVector(ptr(this.context.esp).add(8));
            emitDrop(ptr(args[0]), position, ptr(0));
        }
    });

    Interceptor.attach(engine.getExportByName(config.deleteItem), {
        onEnter(args) {
            const item = ptr(args[0]);
            const key = item.toString();
            const drop = dropsByItem.get(key);
            if (drop === undefined) {
                return;
            }

            dropsByItem.delete(key);
            recentlyDeletedDrops.push({ ...drop, deletedAt: Date.now() });
            send({ type: 'drop-delete', objectId: drop.objectId });
        }
    });

    Interceptor.attach(engine.getExportByName(config.getItem), {
        onEnter(args) {
            const user = ptr(args[0]);
            if (!isMainUser(user)) {
                return;
            }

            const item = ptr(args[1]);
            const position = readVector(ptr(this.context.esp).add(12));
            let drop = item.isNull() ? null : dropsByItem.get(item.toString());
            if (drop === null || drop === undefined) {
                drop = recentlyDeletedDrop(position);
            }

            if (drop !== null) {
                send({
                    type: 'drop-pickup',
                    objectId: drop.objectId,
                    itemId: drop.itemId,
                    count: drop.count
                });
                scheduleInventoryCount(drop.itemId);
            }
        }
    });

    Interceptor.attach(engine.getExportByName(config.die), {
        onEnter(args) {
            const user = ptr(args[0]);
            if (isMainUser(user)) {
                playerDeathPending = true;
                queuePlayerInfo();
            } else if (npcIdsByUser.has(user.toString())) {
                deadNpcUsers.add(user.toString());
                incomingAttackTimes.delete(user.toString());
                otherPlayerAttackTimes.delete(user.toString());
                send({ type: 'npc-death', user: user.toString() });
            }
        }
    });

    Interceptor.attach(engine.getExportByName(config.revive), {
        onEnter(args) {
            if (isMainUser(ptr(args[0]))) {
                player.dead = false;
                emitPlayer('revive');
            }
        }
    });

    for (const name of config.uiCapture) {
        Interceptor.attach(nwindow.getExportByName(name), {
            onEnter() {
                if (uiScript.isNull()) {
                    uiScript = ptr(this.context.ecx);
                    send({ type: 'ui-ready', uiScript: uiScript.toString() });
                    queuePlayerInfo();
                }
            },
            onLeave() {
                if (!worldReady) {
                    dispatchNextCommand();
                }
            }
        });
    }

    clientStateAddress = engine.base.add(config.clientStateRva);
    const actionRequestAddress = engine.base.add(config.actionRequestRva);
    actionRequest = new NativeFunction(
        actionRequestAddress,
        'void',
        ['pointer', 'uint32', 'pointer', 'uint32'],
        'thiscall'
    );

    const movementRequestAddress = engine.base.add(config.movementRequestRva);
    movementRequest = new NativeFunction(
        movementRequestAddress,
        'void',
        [
            'pointer',
            'pointer',
            'float',
            'float',
            'float',
            'float',
            'float',
            'float',
            'pointer',
            'uint32',
            'uint32',
            'uint32'
        ],
        'thiscall'
    );
    Interceptor.attach(movementRequestAddress, {
        onEnter() {
            const candidate = ptr(this.context.esp).add(4).readPointer();
            if (!candidate.isNull() && movementActor.isNull()) {
                movementActor = candidate;
                movementCalibrationLearned = true;
                send({ type: 'movement-calibrated', actor: movementActor.toString() });
            }
        }
    });

    const controllerTickAddress = engine.getExportByName(config.controllerTick);
    installBackgroundMovement(winDrv);
    installHumanCheckHooks(core, engine, nwindow);
    installRestartHooks(engine);
    installSkillHooks(core, engine, nwindow);
    Interceptor.attach(controllerTickAddress, {
        onEnter() {
            controllerTickNumber += 1;

            const now = Date.now();
            if (now - lastPlayerPositionSampleAt >= config.playerPositionSampleIntervalMs) {
                lastPlayerPositionSampleAt = now;
                if (sampleTargetHealth()) {
                    emitPlayer('target-health');
                }

                samplePlayerPosition();
            }

            if (inventorySnapshotPending && !playerUser.isNull() && now >= inventorySnapshotRetryAt) {
                try {
                    emitInventorySnapshot();
                    inventorySnapshotPending = false;
                } catch (error) {
                    inventorySnapshotFailures += 1;
                    inventorySnapshotRetryAt = Date.now() + config.inventorySnapshotRetryMs;

                    if (inventorySnapshotFailures >= config.maximumInventorySnapshotFailures) {
                        reportError('inventory snapshot', error);
                        inventorySnapshotPending = false;
                    }
                }
            }

            tickSkills(now);
            dispatchNextCommand();
        }
    });

    installed = true;
    clearInterval(installTimer);
    send({
        type: 'agent-ready',
        onUserInfo: onUserInfoAddress.toString(),
        onNpcInfo: onNpcInfoAddress.toString(),
        controllerTick: controllerTickAddress.toString()
    });
}

rpc.exports = {
    perform(name, args, requestId, expiresAt) {
        return new Promise((resolve, reject) => {
            queueCommand({ name: name, args: args || [], requestId, expiresAt, resolve, reject });
        });
    },
    cancelCommand(requestId) {
        const index = commands.findIndex(command => command.requestId === requestId);
        if (index < 0) {
            return false;
        }

        const [command] = commands.splice(index, 1);
        command.reject(new Error('The queued C1 command was cancelled.'));

        return true;
    }
};

installTimer = setInterval(tryInstall, 250);
tryInstall();
"""


def build_agent_source(game_window: int = 0) -> str:
    configuration = {
        **SKILL_CONFIG,
        "onUserInfo": ON_USER_INFO,
        "onCharInfo": ON_CHAR_INFO,
        "onNpcInfo": ON_NPC_INFO,
        "deleteUser": DELETE_USER,
        "changeWaitType": CHANGE_WAIT_TYPE,
        "isMe": IS_ME,
        "getMyPawn": GET_MY_PAWN,
        "getMasterLevel": GET_MASTER_LEVEL,
        "groundLineCheck": GROUND_LINE_CHECK,
        "getSelfUser": GET_SELF_USER,
        "isRangedWeapon": IS_RANGED_WEAPON,
        "isAttacking": IS_ATTACKING,
        "isAttackIntended": IS_ATTACK_INTENDED,
        "gameEngine": GAME_ENGINE,
        "userNames": USER_NAMES,
        "gameData": GAME_DATA,
        "getNpcName": GET_NPC_NAME,
        "getNpcExtraData": GET_NPC_EXTRA_DATA,
        "controllerTick": CONTROLLER_TICK,
        "targetSelected": TARGET_SELECTED,
        "targetUnselected": TARGET_UNSELECTED,
        "validateLocation": VALIDATE_LOCATION,
        "hpUpdate": HP_UPDATE,
        "maxHpUpdate": MAX_HP_UPDATE,
        "mpUpdate": MP_UPDATE,
        "maxMpUpdate": MAX_MP_UPDATE,
        "expUpdate": EXP_UPDATE,
        "attackStart": ATTACK_START,
        "attackStop": ATTACK_STOP,
        "attackCanceled": ATTACK_CANCELED,
        "attackWithTarget": ATTACK_WITH_TARGET,
        "attackObservationWindowMs": int(RECENT_ATTACK_TIMEOUT * 1000),
        "setupGauge": SETUP_GAUGE,
        "paramStackTop": PARAM_STACK_TOP,
        "bowAttackGaugeType": 1,
        "maximumAttackCooldownMs": 120000,
        "moveStart": MOVE_START,
        "moveStop": MOVE_STOP,
        "dropItem": DROP_ITEM,
        "spawnItem": SPAWN_ITEM,
        "deleteItem": DELETE_ITEM,
        "getItem": GET_ITEM,
        "deletedDropLifetimeMs": 2000,
        "pickupMatchDistanceSquared": 1024,
        "die": DIE,
        "revive": REVIVE,
        "captchaHooks": (MAKE_BOT_CAPTCHA_IMAGE, NOTIFY_CAPTCHA_IMAGE),
        "setDialogBoxRva": SET_DIALOG_BOX_RVA,
        "restartResponseResultRva": RESTART_RESPONSE_RESULT_RVA,
        "htmlDialogFunctionNames": (
            "Function NWindow.UIScript.SetHtmlDialogMsg",
            "Function Interface.UIScript.SetHtmlDialogMsg",
            "NWindow.UIScript.SetHtmlDialogMsg",
            "Interface.UIScript.SetHtmlDialogMsg",
            "UIScript.SetHtmlDialogMsg",
            "SetHtmlDialogMsg",
        ),
        "uiCapture": UI_CAPTURE,
        "actionRequestRva": ACTION_REQUEST_RVA,
        "uFunctionStaticClass": UFUNCTION_STATIC_CLASS,
        "staticFindObject": STATIC_FIND_OBJECT,
        "processEvent": PROCESS_EVENT,
        "uiScriptObjectNames": (
            "StatusWnd",
            "InventoryWnd",
            "EventInfoWnd",
        ),
        "clientStateRva": CLIENT_STATE_RVA,
        "movementRequestRva": MOVEMENT_REQUEST_RVA,
        "requestInterfaceOffset": 0x68,
        "manualMovementTargetOffset": 0x230,
        "manualMovementStateOffset": 0x6C,
        "manualMovementPostVtableOffset": 0x244,
        "movementPawnLevelOffset": 0x40,
        "movementPawnLocationOffset": 0x1F4,
        "gameWindow": game_window,
        "viewportWndProc": "?ViewportWndProc@UWindowsViewport@@QAEJIIJ@Z",
        "viewportCauseInputEvent": "?CauseInputEvent@UWindowsViewport@@QAEHHW4EInputAction@@M@Z",
        "mouseOneInputKey": 0x01,
        "pressInputAction": 1,
        "releaseInputAction": 3,
        "windowActivate": 0x0006,
        "windowSetFocus": 0x0007,
        "windowKillFocus": 0x0008,
        "windowActivateApp": 0x001C,
        "windowNcActivate": 0x0086,
        # Verified against two distinct NPCs: the request ID is stored at
        # User + 0x08 (and duplicated at +0x6BC in this client build).
        "userObjectIdOffset": 0x08,
        # UUIDATA_TARGET.GetTargetHP and GetTargetMaxHP use this NConsoleWnd getter and User fields.
        "displayedTargetVtableOffset": 0xD0C,
        "targetHpOffset": 0x10,
        "targetMaxHpOffset": 0x14,
        # SetCommonNPCData copies NPCInfoPacket + 0x1C here after parsing the
        # attackable integer from the NpcInfo packet.
        "userAttackableOffset": 0x1AC,
        "doActionFunctionNames": (
            "Function NWindow.UIScript.DoAction",
            "Function Interface.UIScript.DoAction",
            "NWindow.UIScript.DoAction",
            "Interface.UIScript.DoAction",
            "UIScript.DoAction",
            "DoAction",
        ),
        "targetUserFunctionNames": (
            "Function NWindow.UIScript.RequestTargetUser",
            "Function Interface.UIScript.RequestTargetUser",
            "NWindow.UIScript.RequestTargetUser",
            "Interface.UIScript.RequestTargetUser",
            "UIScript.RequestTargetUser",
            "RequestTargetUser",
        ),
        "targetCancelFunctionNames": (
            "Function NWindow.UIScript.RequestTargetCancel",
            "Function Interface.UIScript.RequestTargetCancel",
            "NWindow.UIScript.RequestTargetCancel",
            "Interface.UIScript.RequestTargetCancel",
            "UIScript.RequestTargetCancel",
            "RequestTargetCancel",
        ),
        "restartFunctionNames": (
            "Function NWindow.UIScript.ExecRestart",
            "Function Interface.UIScript.ExecRestart",
            "NWindow.UIScript.ExecRestart",
            "Interface.UIScript.ExecRestart",
            "UIScript.ExecRestart",
            "ExecRestart",
        ),
        "characterSelectFunctionNames": (
            "Function NWindow.UIScript.RequestCharacterSelect",
            "Function Interface.UIScript.RequestCharacterSelect",
            "NWindow.UIScript.RequestCharacterSelect",
            "Interface.UIScript.RequestCharacterSelect",
            "UIScript.RequestCharacterSelect",
            "RequestCharacterSelect",
        ),
        "setSelectedCharacterFunctionNames": (
            "Function NWindow.UIScript.SetSelectedCharacter",
            "Function Interface.UIScript.SetSelectedCharacter",
            "NWindow.UIScript.SetSelectedCharacter",
            "Interface.UIScript.SetSelectedCharacter",
            "UIScript.SetSelectedCharacter",
            "SetSelectedCharacter",
        ),
        "maximumCharacterSlots": 16,
        "inventoryCountFunctionNames": (
            "Function NWindow.UIScript.GetInventoryItemCount",
            "Function Interface.UIScript.GetInventoryItemCount",
            "NWindow.UIScript.GetInventoryItemCount",
            "Interface.UIScript.GetInventoryItemCount",
            "UIScript.GetInventoryItemCount",
            "GetInventoryItemCount",
        ),
        "inventoryCountReturnOffset": 0x0C,
        "inventoryCountRefreshDelaysMs": (200, 1000),
        # Recovered from the verified NWindow build's live
        # execGetAllInvenItem implementation.
        "inventoryManagerGlobalRva": 0xF33208,
        "inventoryControllerOffset": 0x104,
        "getInventoryContainerRva": 0x594690,
        "inventoryCategories": (0, 1, 2, 3),
        "maximumInventoryItems": 512,
        "inventoryObjectIdOffset": 0x00,
        "inventoryItemIdOffset": 0x04,
        "inventoryItemCountOffset": 0x0C,
        "inventorySnapshotRetryMs": 250,
        "playerPositionSampleIntervalMs": 100,
        "maximumInventorySnapshotFailures": 40,
        "playerInfoFunctionNames": (
            "Function NWindow.UIScript.GetPlayerInfo",
            "Function Interface.UIScript.GetPlayerInfo",
            "NWindow.UIScript.GetPlayerInfo",
            "Interface.UIScript.GetPlayerInfo",
            "UIScript.GetPlayerInfo",
            "GetPlayerInfo",
        ),
        "playerInfoParameterSize": 0x200,
        "playerInfoLevelOffset": 0x34,
        # Offsets 0x40/0x44 are skill points, not total experience.
        # OnExpUpdate is the authoritative total-experience source.
        "playerInfoHpOffset": 0x48,
        "playerInfoMaxHpOffset": 0x4C,
        "playerInfoMpOffset": 0x50,
        "playerInfoMaxMpOffset": 0x54,
        "maximumPlayerLevel": 255,
    }

    return AGENT_TEMPLATE.replace("__CONFIG__", json.dumps(configuration)).replace("__SKILL_AGENT__", SKILL_AGENT)
