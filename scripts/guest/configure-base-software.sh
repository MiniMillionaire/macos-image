#!/bin/bash
set -euo pipefail
[[ $(id -un) == admin && $(sw_vers -productVersion) == 26.7.5 && $(sw_vers -buildVersion) == 25G450 ]]
[[ -f /private/tmp/base-software-installation.json ]]
sudo -n /usr/sbin/chown -R -P admin:staff /opt/homebrew /Users/admin/.rbenv /Users/admin/.homebrew \
  /Users/admin/.zprofile /Users/admin/.profile /Users/admin/.gitconfig /Users/admin/.ssh /Users/admin/actions-runner
sudo -n /usr/sbin/chown -R -P root:wheel /Library/Developer/CommandLineTools /usr/local/share/gcm-core
sudo -n /usr/sbin/chown root:wheel /usr/local/libexec/miso-tart-supervisor \
  /Library/LaunchDaemons/dev.macos-image.tart-guest-daemon.plist /Library/LaunchDaemons/limit.maxfiles.plist \
  /Library/LaunchAgents/dev.macos-image.tart-guest-agent.plist
sudo -n /usr/bin/xcode-select --switch /Library/Developer/CommandLineTools
if [[ -e /Users/runner || -L /Users/runner ]]; then
  [[ -L /Users/runner && $(readlink /Users/runner) == /Users/admin ]]
else
  sudo -n ln -s /Users/admin /Users/runner
fi
source "$HOME/.zprofile"
eval "$(rbenv init - bash)"
jq -e '.method == "accepted-base-software" and .transfer == "native-tar-over-ssh" and
  .sourceReadOnly == true and .archiveExit == 0 and .extractionExit == 0 and
  .target == {version:"26.7.5",build:"25G450"} and
  .sourceTarget == {version:"26.6.1",build:"25G76"}' /private/tmp/base-software-installation.json >/dev/null
[[ $(git -C /opt/homebrew rev-parse HEAD) == $(jq -er .homebrewRevision /private/tmp/base-software-installation.json) ]]
[[ $(ruby -e 'print RUBY_VERSION') == 4.0.10 && $(gem --version) == 4.0.20 ]]
[[ $(/opt/homebrew/opt/python@3.15/bin/python3.15 -c 'import platform; print(platform.python_version())') == 3.15.3 ]]
[[ $(brew --version | head -1) == 'Homebrew 7.0.20' ]]
sudo -n /usr/sbin/DevToolsSecurity -enable
sudo -n /usr/bin/safaridriver --enable
sudo -n /usr/sbin/systemsetup -setsleep Off >/dev/null
sudo -n /usr/sbin/systemsetup -setcomputersleep Off >/dev/null
sudo -n /usr/bin/tmutil disable
for volume in / /System/Volumes/Data /System/Volumes/Preboot; do
  sudo -n /usr/bin/mdutil -i off "$volume"
done
export GUEST_USERNAME=admin GUEST_PASSWORD=admin
/usr/bin/expect /private/tmp/enable-automation-mode.expect
automationmodetool status
brew missing
brew linkage --test
/usr/local/bin/git-credential-manager --version
git lfs version
node --version
bundle --version
/usr/bin/csrutil status | grep -Fx 'System Integrity Protection status: enabled.'
/usr/bin/csrutil authenticated-root status | grep -Fx 'Authenticated Root status: enabled'
jq -n --arg ruby "$(ruby -e 'print RUBY_VERSION')" --arg rubygems "$(gem --version)" \
  --arg python "$(/opt/homebrew/opt/python@3.15/bin/python3.15 -c 'import platform; print(platform.python_version())')" \
  --arg homebrew "$(git -C /opt/homebrew rev-parse HEAD)" \
  '{target:{version:"26.7.5",build:"25G450"},configured:true,ruby:$ruby,rubygems:$rubygems,
    python:$python,homebrewRevision:$homebrew,sipEnabled:true,authenticatedRootEnabled:true}' \
  > /private/tmp/base-software-configured.json
printf 'Accepted Base software configured on native26.7.5\n'
