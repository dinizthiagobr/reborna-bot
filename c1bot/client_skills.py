"""Native skill hooks for the verified C1 client."""

SKILL_CONFIG = {
    "skillUsed": (
        "?OnReceiveMagicSkillUse@UGameEngine@@UAEXPAUUser@@0AAVL2ParamStack@@@Z",
        "?OnReceiveMagicSkillUse@UGameEngine@@UAEXPAUUser@@HAAVL2ParamStack@@@Z",
    ),
    "skillCanceled": "?OnReceiveMagicSkillCanceled@UGameEngine@@UAEXPAUUser@@@Z",
    "skillLaunched": "?OnReceiveMagicSkillLaunched@UGameEngine@@UAEHPAUUser@@0HHHHH@Z",
    "showDamage": "?ShowDamageText@UGameEngine@@UAEHPAUUser@@AB_JW4EDTValueType@@IH@Z",
    "getSkillData": "?GetMSData@FL2GameData@@QAEPAUFL2MagicSkillData@@GEG@Z",
    "getSkillName": "?GetName@FL2MagicSkillData@@QBEPB_WXZ",
    # NConsoleWnd::EachSkillInfo, ::ReceiveSkillList and ::ProcessUseSkill.
    "skillInfoRva": 0x54EA10,
    "skillListReceivedRva": 0x549250,
    "useSkillRva": 0x501D10,
    # NConsoleWnd::RequestSelfTarget, ::AddAbnormalStatus and ::ClearAbnormalStatus.
    "selectSelfRva": 0x548300,
    "activeBuffsRva": 0x548B40,
    "clearBuffsRva": 0x549180,
    "activeBuffClearGraceMs": 100,
    # Return address of the outgoing combat damage message's ShowDamageText call.
    "outgoingDamageCallerRva": 0x34C70C,
    # FL2MagicSkillData fields returned by the NWindow skill data API.
    "skillMpCostOffset": 0x22,
    "skillRangeOffset": 0x54,
    "skillStartConfirmationMs": 3000,
    "requestSkillListFunctionNames": (
        "Function NWindow.UIScript.RequestSkillList",
        "Function Interface.UIScript.RequestSkillList",
        "NWindow.UIScript.RequestSkillList",
        "Interface.UIScript.RequestSkillList",
        "UIScript.RequestSkillList",
        "RequestSkillList",
    ),
}

SKILL_AGENT = r"""
const nativeSkillReadyAt = new Map();
const skillStackReads = new Map();
let learnedCombatSkills = new Map();
let pendingSkillRows = [];
let skillListPublishAt = 0;
let getSkillData = null;
let getSkillName = null;
let consoleWindowAddress = ptr(0);
let useSkill = null;
let selectSelf = null;
let activeBuffs = new Set();
let activeBuffClearAt = 0;
let localSkillBusyUntil = 0;
let pendingSkillCast = null;
let requestedSkillList = false;
let observedSkillList = false;
let skillListRequestAt = 0;

function resetSkillWorld() {
    nativeSkillReadyAt.clear();
    skillStackReads.clear();
    learnedCombatSkills = new Map();
    pendingSkillRows = [];
    skillListPublishAt = 0;
    activeBuffs = new Set();
    activeBuffClearAt = 0;
    localSkillBusyUntil = 0;
    pendingSkillCast = null;
    requestedSkillList = false;
    observedSkillList = false;
    skillListRequestAt = 0;
}

function publishCombatSkills() {
    const skills = new Map();

    for (const [passive, level, sublevel, skillId, disabled] of pendingSkillRows) {
        if (passive !== 0 || disabled !== 0 || skillId < 1 || skillId > 0x7fffffff || level < 1) {
            continue;
        }

        let name = '';
        let mpCost = null;
        let castRange = null;
        const data = skillId <= 0xffff && level <= 0xff && sublevel <= 0xffff
            ? getSkillData(gameData, skillId, level, sublevel) : ptr(0);
        if (!data.isNull()) {
            name = readWideString(getSkillName(data));
            const mp = data.add(config.skillMpCostOffset).readS16();
            const range = data.add(config.skillRangeOffset).readS32();
            mpCost = mp >= 0 ? mp : null;
            castRange = range > 0 ? range : null;
        }

        skills.set(skillId, { skillId, name: usableName(name) ? name : 'Skill #' + skillId, level, mpCost, castRange });
    }

    pendingSkillRows = [];
    skillListPublishAt = 0;
    const snapshot = [...skills.values()];
    if (!observedSkillList || JSON.stringify(snapshot) !== JSON.stringify([...learnedCombatSkills.values()])) {
        send({ type: 'skill-list', skills: snapshot });
    }

    learnedCombatSkills = skills;
    observedSkillList = true;
}

function updateSkillCooldown(skillId, durationMs) {
    nativeSkillReadyAt.set(skillId, Date.now() + durationMs);
    send({ type: 'skill-cooldown', skillId, durationMs });
}

function observeSkillUse(values) {
    // The stack starts with cast bar, skill ID, rank, sublevel, hit time,
    // reuse group and reuse duration. The caster and target are separate arguments.
    const [, skillId, , , hitTimeMs, , reuseMs] = values;
    if (skillId < 1 || skillId > 0x7fffffff || hitTimeMs === undefined || hitTimeMs > 0x7fffffff) {
        return;
    }

    if (reuseMs <= 0x7fffffff) {
        updateSkillCooldown(skillId, reuseMs);
    }

    localSkillBusyUntil = Date.now() + hitTimeMs;
    const cast = pendingSkillCast;
    if (cast !== null && !cast.started && cast.skillId === skillId) {
        cast.started = true;
        cast.deadline = Date.now() + hitTimeMs + 1000;
        send({ type: 'skill-started', commandId: cast.commandId, skillId, target: cast.target.toString(), hitTimeMs });
    }
}

function resolveSkillCast(reason) {
    if (pendingSkillCast === null) {
        return;
    }

    const { commandId, skillId, target } = pendingSkillCast;
    pendingSkillCast = null;
    send({ type: 'skill-resolved', commandId, skillId, target: target.toString(), reason });
}

function skillConditionsAllow(enemyHpAbove, playerMpAbove) {
    if (enemyHpAbove >= 0) {
        const health = readTargetHealth();
        if (health === null || health.hp * 100 <= health.maxHp * enemyHpAbove) {
            return false;
        }
    }

    if (playerMpAbove >= 0) {
        try {
            const stats = queryPlayerInfo();

            return stats.mp * 100 > stats.maxMp * playerMpAbove;
        } catch (error) {
            return false;
        }
    }

    return true;
}

function canBuffSelf() {
    if (!refreshLocalObjects() || playerUser.isNull() || player.dead || player.sitting || player.combatBusy ||
        pendingSkillCast !== null) {
        return false;
    }

    return !hasRecentAttacker();
}

function dispatchSelfSelection(probe = false) {
    if (probe) {
        if (!refreshLocalObjects() || playerUser.isNull() || player.dead) {
            return false;
        }
    } else if (!canBuffSelf()) {
        return false;
    }

    const window = consoleWindowAddress.readPointer();
    if (window.isNull()) {
        return false;
    }

    selectSelf(window);

    return true;
}

function dispatchSkillCast(command, selfBuff = false) {
    const [skillId, targetId, enemyHpAbove, playerMpAbove] = command.args;
    const target = ptr(targetId);
    const skill = learnedCombatSkills.get(skillId);
    const now = Date.now();
    if ((!selfBuff && !canFightTarget(target, now)) || skill === undefined || useSkill === null || pendingSkillCast !== null ||
        now < localSkillBusyUntil || now < (nativeSkillReadyAt.get(skillId) ?? 0) || player.dead || player.sitting ||
        (skill.mpCost !== null && player.mp < skill.mpCost)) {
        return false;
    }

    if (!selfBuff && isCrowdedTarget(target, command.args.slice(4), now)) {
        return false;
    }

    if (!skillConditionsAllow(enemyHpAbove, playerMpAbove)) {
        return false;
    }

    if (selfBuff && (activeBuffs.has(skillId) || !canBuffSelf() || !playerUser.equals(target) ||
        !currentTarget.equals(target) || !readDisplayedTarget().equals(target))) {
        return false;
    }

    const window = consoleWindowAddress.readPointer();
    if (window.isNull()) {
        return false;
    }

    pendingSkillCast = {
        commandId: command.requestId, skillId, target, deadline: now + config.skillStartConfirmationMs,
        started: false, launched: false, hit: false
    };
    send({ type: 'skill-dispatched', commandId: command.requestId, skillId, target: target.toString() });

    try {
        useSkill(window, skillId, 0, 0);
    } catch (error) {
        resolveSkillCast('client-error');
        send({ type: 'skill-error', message: String(error) });
    }
}

function tickSkills(now) {
    if (activeBuffClearAt !== 0 && now >= activeBuffClearAt) {
        activeBuffClearAt = 0;
        publishActiveBuffs([]);
    }

    if (pendingSkillCast !== null && now >= pendingSkillCast.deadline) {
        const cast = pendingSkillCast;
        resolveSkillCast(cast.hit ? 'hit' : (cast.started ? 'cast-ended' : 'start-unconfirmed'));
    }

    if (skillListPublishAt !== 0 && now >= skillListPublishAt && !playerUser.isNull()) {
        publishCombatSkills();
    }

    if (!worldReady || playerUser.isNull() || observedSkillList || requestedSkillList || useSkill === null) {
        return;
    }

    if (skillListRequestAt === 0) {
        skillListRequestAt = now + 2000;
    }

    if (now >= skillListRequestAt) {
        requestedSkillList = true;

        try {
            dispatchReflected('RequestSkillList', config.requestSkillListFunctionNames, null);
        } catch (error) {
            send({ type: 'skill-error', message: String(error) });
        }
    }
}

function captureSkillStack(context, stack, limit = 7) {
    context.previous = skillStackReads.get(context.threadId);
    if (context.previous !== undefined && context.previous.stack.equals(stack)) {
        return;
    }

    context.reads = { stack, limit, values: [] };
    skillStackReads.set(context.threadId, context.reads);
}

function finishSkillStack(context) {
    if (context.reads === undefined) {
        return [];
    }

    if (context.previous === undefined) {
        skillStackReads.delete(context.threadId);
    } else {
        skillStackReads.set(context.threadId, context.previous);
    }

    return context.reads.values;
}

function publishActiveBuffs(skillIds) {
    const next = new Set(skillIds);
    if (next.size !== activeBuffs.size || skillIds.some(id => !activeBuffs.has(id))) {
        activeBuffs = next;
        send({ type: 'active-buffs', skillIds: [...activeBuffs] });
    }
}

function observeActiveBuffs(skillIds) {
    // C1 clears the displayed effects before rebuilding the list, even for effects that remain active.
    if (skillIds.length === 0 && activeBuffs.size !== 0) {
        if (activeBuffClearAt === 0) {
            activeBuffClearAt = Date.now() + config.activeBuffClearGraceMs;
        }

        return;
    }

    activeBuffClearAt = 0;
    publishActiveBuffs(skillIds);
}

function installSkillHooks(core, engine, nwindow) {
    consoleWindowAddress = nwindow.base.add(config.inventoryManagerGlobalRva);
    useSkill = new NativeFunction(nwindow.base.add(config.useSkillRva), 'void',
                                  ['pointer', 'int', 'int', 'int'], 'thiscall');
    selectSelf = new NativeFunction(nwindow.base.add(config.selectSelfRva), 'void', ['pointer'], 'thiscall');
    getSkillData = new NativeFunction(engine.getExportByName(config.getSkillData), 'pointer',
                                      ['pointer', 'uint16', 'uint8', 'uint16'], 'thiscall');
    getSkillName = new NativeFunction(engine.getExportByName(config.getSkillName), 'pointer',
                                      ['pointer'], 'thiscall');

    Interceptor.attach(core.getExportByName(config.paramStackTop), {
        onEnter() {
            const reads = skillStackReads.get(this.threadId);
            if (reads !== undefined && reads.values.length < reads.limit && this.context.ecx.equals(reads.stack)) {
                this.reads = reads;
            }
        },
        onLeave(result) {
            if (this.reads !== undefined) {
                this.reads.values.push(result.toUInt32());
            }
        }
    });

    Interceptor.attach(nwindow.base.add(config.skillListReceivedRva), {
        onLeave() {
            skillListPublishAt = Date.now() + 75;
        }
    });

    Interceptor.attach(nwindow.base.add(config.skillInfoRva), {
        onEnter(args) {
            captureSkillStack(this, ptr(args[0]));
        },
        onLeave() {
            const values = finishSkillStack(this);
            if (values.length >= 5) {
                pendingSkillRows.push(values);
                skillListPublishAt = Date.now() + 75;
            }
        }
    });

    Interceptor.attach(nwindow.base.add(config.activeBuffsRva), {
        onEnter(args) {
            captureSkillStack(this, ptr(args[0]), 1 + 5 * 512);
        },
        onLeave() {
            const [count, ...rows] = finishSkillStack(this);
            // The local effect list starts with a count followed by five fields per effect.
            if (rows.length === count * 5) {
                const ids = rows.filter((id, index) => index % 5 === 0 && id > 0 && id <= 0x7fffffff);
                observeActiveBuffs(ids);
            }
        }
    });

    Interceptor.attach(nwindow.base.add(config.clearBuffsRva), {
        onLeave() {
            observeActiveBuffs([]);
        }
    });

    for (const name of config.skillUsed) {
        Interceptor.attach(engine.getExportByName(name), {
            onEnter(args) {
                const caster = ptr(args[0]);
                if (!isMainUser(caster)) {
                    const attacker = caster.toString();
                    if (name === config.skillUsed[0]) {
                        const targetUser = ptr(args[1]);
                        const target = targetUser.toString();
                        if (!caster.isNull() && !npcIdsByUser.has(attacker) && npcIdsByUser.has(target) &&
                            !deadNpcUsers.has(target) &&
                            targetUser.add(config.userAttackableOffset).readU32() !== 0) {
                            otherPlayerAttackTimes.set(target, Date.now());
                            send({ type: 'skill-attack', attacker, target, otherPlayer: true, hit: false });
                        } else if (npcIdsByUser.has(attacker) && !deadNpcUsers.has(attacker) &&
                                   isMainUser(targetUser) &&
                                   caster.add(config.userAttackableOffset).readU32() !== 0) {
                            incomingAttackTimes.set(attacker, Date.now());
                            send({ type: 'incoming-attack', attacker, target, hit: false });
                        }
                    }

                    return;
                }

                captureSkillStack(this, ptr(args[2]));
            },
            onLeave() {
                observeSkillUse(finishSkillStack(this));
            }
        });
    }

    Interceptor.attach(engine.getExportByName(config.skillLaunched), {
        onEnter(args) {
            const cast = pendingSkillCast;
            if (cast !== null && cast.started && cast.target.equals(args[1]) &&
                cast.skillId === args[4].toUInt32() && isMainUser(ptr(args[0]))) {
                cast.launched = true;
                cast.deadline = Math.max(cast.deadline, Date.now() + 1000);
            }
        }
    });

    const outgoingDamageCaller = engine.base.add(config.outgoingDamageCallerRva);
    Interceptor.attach(engine.getExportByName(config.showDamage), {
        onEnter(args) {
            const cast = pendingSkillCast;
            if (cast === null || !cast.launched || cast.hit || !cast.target.equals(args[0]) ||
                !this.returnAddress.equals(outgoingDamageCaller) || args[2].toUInt32() !== 3 ||
                args[1].readS64().toNumber() >= 0) {
                return;
            }

            cast.hit = true;
            cast.deadline = Math.min(cast.deadline, Date.now() + 150);
            send({ type: 'skill-hit', commandId: cast.commandId, skillId: cast.skillId,
                   attacker: playerUser.toString(), target: cast.target.toString() });
        }
    });

    Interceptor.attach(engine.getExportByName(config.skillCanceled), {
        onEnter(args) {
            if (isMainUser(ptr(args[0]))) {
                localSkillBusyUntil = 0;
                resolveSkillCast('canceled');
            }
        }
    });
}
"""
