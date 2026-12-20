# macOS 27.4 beta 1

This profile publishes locally constructed and accepted 26D5036g images under
`27.4-beta1`. Use `local_publication` in the publication workflow; this profile
does not configure an installer URL for CI construction.

The `prereleaseAlias` adds `27.4-beta` at the same digest. Use `aliases_only` to
add it to an existing publication without uploading the image again.
