require 'json'
require 'openssl'
require 'psych'
require 'rbconfig'
require 'zlib'

puts JSON.generate(
  version: RUBY_VERSION,
  platform: RUBY_PLATFORM,
  host: RbConfig::CONFIG.fetch('host'),
  openssl: OpenSSL::OPENSSL_VERSION,
  psych: Psych::LIBYAML_VERSION,
  zlib: Zlib::ZLIB_VERSION
)
