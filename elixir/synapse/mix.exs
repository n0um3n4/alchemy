defmodule Alchemy.Synapse.MixProject do
  use Mix.Project

  def project do
    [
      app: :alchemy_synapse,
      version: "0.0.1",
      elixir: "~> 1.18",
      package: [licenses: ["Unlicense"]],
      escript: [main_module: Alchemy.Synapse.Cli, name: "synapse", emu_args: "-noinput"],
      deps: [
        {:alchemy_contracts, path: ".."},
        {:alchemy_mcp, path: "../mcp"},
        {:anubis_mcp, "== 2.2.0"},
        {:postgrex, "== 0.22.4"}
      ]
    ]
  end

  def application, do: [extra_applications: [:crypto, :logger]]
end
