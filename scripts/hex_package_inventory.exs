# Read literal Hex locks and metadata without evaluating the source file.
[project] = System.argv()

{:%{}, _, entries} =
  Code.string_to_quoted!(File.read!(Path.join(project, "mix.lock")), emit_warnings: false)

packages =
  Enum.map(entries, fn {app, {:{}, _, [:hex, name, version, _, _, _, "hexpm", checksum]}} ->
    directory = Path.join([project, "deps", Atom.to_string(app)])

    {:ok, metadata} =
      :file.consult(String.to_charlist(Path.join(directory, "hex_metadata.config")))

    licenses = for {"licenses", values} <- metadata, license <- values, do: license
    true = licenses != []

    %{
      name: Atom.to_string(name),
      version: version,
      sha256: checksum,
      licenses: licenses,
      directory: directory
    }
  end)

IO.puts(JSON.encode!(packages))
