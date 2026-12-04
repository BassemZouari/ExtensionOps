'use strict';
const { win32 } = require('node:path');

async function enrollRestartVerified({ source, expectedDigest, transactionId }, ports) {
  let mutationAttempted = false, stage = 'validation', identity;
  const fail = (code, message) => { throw Object.assign(new Error(message), { code }); };
  const journal = async (phase, details = {}) => {
    try {
      await ports.record(Object.freeze({ ...details, transactionId, phase }));
    } catch (cause) {
      throw Object.assign(new Error(`Journal failed: ${phase}`, { cause }),
        { code: 'JOURNAL_FAILURE', phase });
    }
  };
  const pathKey = value => {
    if (typeof value !== 'string' || !/^[a-z]:[\\/]/i.test(value)) return null;
    return win32.normalize(value).replace(/[\\]+$/, '').toLowerCase();
  };
  const snapshot = item => item == null ? null : Object.freeze({
    id: item.id, name: item.name, version: item.version,
    path: item.path, enabled: item.enabled,
    reload_observed: item.reload_observed
  });
  const checkItem = (item, version, reference) => {
    if (!item) fail('MISSING', `${stage}: extension missing`);
    if (item.enabled !== true) fail('DISABLED', `${stage}: extension not enabled`);
    if (typeof item.id !== 'string' || !/^[a-p]{32}$/.test(item.id) ||
        typeof item.name !== 'string' || !item.name ||
        item.version !== version || pathKey(item.path) !== pathKey(source) ||
        (reference && (item.id !== reference.id || item.name !== reference.name ||
          item.version !== reference.version ||
          pathKey(item.path) !== pathKey(reference.path))))
      fail('DRIFT', `${stage}: identity, path, or version drift`);
  };
  const checkInventory = async (version,label) => {
    stage = label;
    const items = await ports.inventory();
    if (!Array.isArray(items)) fail('INVENTORY_INVALID', `${stage}: invalid inventory`);
    await journal(label+'-inventory', { items: items.map(snapshot) });
    const matches = items.filter(item => item && item.id === identity.id);
    if (!matches.length) fail('MISSING', `${stage}: enrolled identity missing`);
    checkItem(matches[0], version, identity);
    if (items.length !== 1) fail('INVENTORY_EXTRA', `${stage}: unexpected entries`);
  };
  const checkDigest = async label => {
    stage = label;
    const actual = await ports.digest(source);
    if (typeof actual !== 'string' || !/^[a-f0-9]{64}$/i.test(actual) ||
        actual.toLowerCase() !== expectedDigest.toLowerCase())
      fail('SOURCE_DRIFT', `${label}: source digest mismatch`);
    await journal(`${label}-verified`, { digest: actual.toLowerCase() });
  };

  try {
    if (typeof transactionId !== 'string' || !/^[a-f0-9]{32}$/i.test(transactionId) ||
        typeof expectedDigest !== 'string' || !/^[a-f0-9]{64}$/i.test(expectedDigest) ||
        !pathKey(source) || !win32.isAbsolute(source))
      fail('INPUT_INVALID', 'Require hex32 transaction ID, hex64 digest, local drive path');
    source = win32.normalize(source);
    stage = 'preflight';
    const initial = await ports.inventory();
    if (!Array.isArray(initial)) fail('INVENTORY_INVALID', 'Invalid initial inventory');
    if (initial.length) fail('INVENTORY_NONEMPTY', 'Enrollment requires empty inventory');
    const manifest = await ports.manifest(source);
    const version = manifest && manifest.version;
    if (typeof version !== 'string' || !version) fail('MANIFEST_INVALID', 'Missing version');
    await journal('preflight-verified', { source, version });
    await checkDigest('before-load');

    stage = 'load';
    await journal('load-intent', { source });
    mutationAttempted = true;
    const loaded = snapshot(await ports.load(source));
    await journal('load-observation', { item: loaded });
    checkItem(loaded, version);
    identity = loaded;
    await checkDigest('after-load');
    await checkInventory(version,'after-load');

    stage = 'reload';
    await journal('reload-intent', { id: identity.id });
    const reloaded = snapshot(await ports.reload(identity.id));
    await journal('reload-observation', { item: reloaded });
    checkItem(reloaded, version, identity);
    if (reloaded.reload_observed !== true)
      fail('RELOAD_UNCONFIRMED', 'Normal management reload was not observed');
    await checkDigest('after-reload');
    await checkInventory(version,'after-reload');
    await checkDigest('before-restart');

    stage = 'restart';
    await journal('restart-intent', { id: identity.id });
    const r = await ports.restart();
    const restart = Object.freeze({
      beforePid: r?.beforePid, afterPid: r?.afterPid,
      beforeBrowser: r?.beforeBrowser, afterBrowser: r?.afterBrowser,
      shutdownVerified: r?.shutdownVerified
    });
    await journal('restart-observation', { restart });
    if (!Number.isSafeInteger(restart.beforePid) || restart.beforePid <= 0 ||
        !Number.isSafeInteger(restart.afterPid) || restart.afterPid <= 0 ||
        restart.beforePid === restart.afterPid || restart.shutdownVerified !== true ||
        typeof restart.beforeBrowser !== 'string' || !restart.beforeBrowser ||
        restart.beforeBrowser !== restart.afterBrowser)
      fail('RESTART_UNCONFIRMED', 'Distinct processes and matching browser not verified');
    await checkInventory(version,'after-restart');
    await checkDigest('after-restart');
    const result = Object.freeze({
      outcome: 'success', transactionId, identity, restart,
      verifiedGuarantee: 'one-tested-restart', recoveryPerformed: false,
      evidence: 'historical-one-tested-restart-only',
      functionalHealth: 'not-verified', dataPersistence: 'not-verified'
    });
    stage = 'terminal-success';
    await journal('terminal-success', result);
    return result;
  } catch (error) {
    // An ambiguous terminal write may already exist; do not write contradictory evidence.
    if(stage==='terminal-success')throw error;
    try {
      await journal('terminal-unsuccessful', {
        outcome: !mutationAttempted || ['MISSING','DISABLED','DRIFT','INVENTORY_EXTRA','SOURCE_DRIFT'].includes(error.code) ? 'negative' : 'uncertain',
        mutationAttempted, recoveryPerformed:false,
        stage, code: error.code || 'PORT_FAILURE', message: String(error.message || error)
      });
    } catch (journalError) {
      throw new AggregateError([error, journalError], 'Enrollment and terminal recording failed');
    }
    throw error;
  }
}

module.exports = { enrollRestartVerified };
