defmodule Alchemy.Synapse.MixProject do
  use Mix.Project

  def project do
    [
      app: :alchemy_synapse,
      version: "0.0.1",
      elixir: "~> 1.18",
      package: [licenses: ["Unlicense"]],
      deps: [{:alchemy_contracts, path: ".."}, {:postgrex, "== 0.22.4"}]
    ]
  end

  def application, do: [extra_applications: [:crypto]]
end
