const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const script = fs.readFileSync(path.join(__dirname, '../scripts/guest/verify-image.sh'), 'utf8');
const code = script.split("<<'JAVASCRIPT'\n")[1].split('\nJAVASCRIPT')[0];
const bounds = {X: 0, Y: 0, Width: 640, Height: 48};
function window(owner, layer, pid) {
    return {kCGWindowOwnerName: owner, kCGWindowLayer: layer, kCGWindowOwnerPID: pid,
            kCGWindowBounds: bounds, kCGWindowAlpha: 1, kCGWindowName: 'Private title'};
}
const compositor = window('Window Server', 99, 76);
const menu = window('Window Server', 24, 76);
const alert = window('SecurityAgent', 8, 181);
const notification = window('Notification Center', 21, 399);
const app = {activationPolicy: 0, bundleIdentifier: 'com.apple.TextEdit', localizedName: 'TextEdit', processIdentifier: 201};

function check(frames, expected, seconds, allowNotifications = false) {
    let frame = 0, elapsed = 0;
    const current = () => frames[Math.min(frame, frames.length - 1)];
    const identity = value => value;
    const context = {
        ObjC: {import() {}, castRefToObject: identity, deepUnwrap: identity, unwrap: identity},
        $: {
            kCGMainMenuWindowLevelKey: 24, kCGDockWindowLevelKey: 20, kCGStatusWindowLevelKey: 25,
            CGWindowLevelForKey: identity,
            CGSessionCopyCurrentDictionary: () => ({kCGSSessionUserNameKey: 'admin', kCGSSessionOnConsoleKey: true,
                kCGSessionLoginDoneKey: true, CGSSessionScreenIsLocked: current().locked || false}),
            CGWindowListCopyWindowInfo: () => current().windows,
            NSWorkspace: {sharedWorkspace: {get runningApplications() {
                const apps = current().apps || [];
                return {count: apps.length, objectAtIndex: index => apps[index]};
            }}}
        },
        console: {log() {}},
        delay(value) { assert.equal(value, 2); elapsed += value; frame++; assert(elapsed <= 20); }
    };
    vm.runInNewContext(code, context);
    const invoke = () => context.run(['admin', String(allowNotifications)]);
    if (expected instanceof RegExp) {
        assert.throws(invoke, error => expected.test(error.message) && !error.message.includes('Private title'));
    } else {
        assert.match(invoke(), new RegExp(expected));
    }
    assert.equal(elapsed, seconds);
}

check([{windows: [menu]}], 'Verified clean desktop', 0);
check([{windows: [compositor, compositor, compositor]}, {windows: [menu]}], 'Verified clean desktop', 2);
check([{windows: [compositor]}], /Unexpected desktop windows: .*"owner":"Window Server".*"pid":76.*"layer":99.*"bounds":.*"alpha":1/, 20);
check([{windows: [compositor, alert]}], /Unexpected desktop windows: .*SecurityAgent/, 0);
check([{windows: [compositor]}, {windows: [alert]}], /Unexpected desktop windows: .*SecurityAgent/, 2);
check([{windows: [compositor]}, {windows: [window('TextEdit', 0, 201)], apps: [app]}],
    /Unexpected desktop application: TextEdit; windows: .*"layer":0/, 2);
check([{windows: [compositor]}, {windows: [], locked: true}], /not logged in and unlocked/, 2);
check([{windows: [notification]}], /Unexpected desktop windows: .*Notification Center/, 0);
check([{windows: [notification]}], 'one permitted Notification Center window', 0, true);
console.log('Desktop layout acceptance tests passed.');
