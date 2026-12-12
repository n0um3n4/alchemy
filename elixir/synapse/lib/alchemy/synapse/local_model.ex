defmodule Alchemy.Synapse.LocalModel do
  @moduledoc false
  use GenServer

  @python "/usr/bin/python3"
  @digest "2e8040ceae7815abe0dcb3540b9995eaa1fa0d2ca9e797d0a635ae4433c68c2d"
  @bytes 768 * 1024 * 1024
  @weight_bytes 105_454_432

  def configure(script, executable, model) do
    if Enum.all?([script, executable, model], &(Path.type(&1) == :absolute)) do
      case System.cmd(@python, ["-I", script, "verify", executable, model],
             stderr_to_stdout: true
           ) do
        {value, 0} ->
          case JSON.decode(value) do
            {:ok, %{"event" => "verified", "model_sha256" => @digest}} ->
              {:ok, {script, executable, model}}

            _ ->
              {:error, :unavailable_model}
          end

        _ ->
          {:error, :unavailable_model}
      end
    else
      {:error, :invalid_input}
    end
  rescue
    _ -> {:error, :unavailable_model}
  end

  def profile do
    %{
      digest: @digest,
      roles: [:local_count],
      context: 256,
      weights: @weight_bytes,
      runtime: @bytes - @weight_bytes,
      cache_per_token: 0,
      margin: 0,
      latency_us: 1_000_000
    }
  end

  def headroom do
    with {:ok, contents} <- File.read("/proc/meminfo"),
         [_, kilobytes] <- Regex.run(~r/^MemAvailable:\s+(\d+) kB$/m, contents) do
      div(String.to_integer(kilobytes) * 1024 * 4, 5)
    else
      _ -> 0
    end
  end

  def start(nil), do: {:ok, nil}
  def start(config), do: GenServer.start_link(__MODULE__, config)

  def infer(server, @digest, :count, %{observed: observed})
      when is_pid(server) and observed in [1, 2],
      do: GenServer.call(server, {:count, observed}, 6_000)

  def infer(_, digest, role, input), do: Alchemy.Synapse.Profile.infer(digest, role, input)

  @impl true
  def init(config), do: {:ok, %{config: config, active: nil}}

  @impl true
  def handle_call({:count, observed}, {caller, _} = from, %{active: nil} = state) do
    {script, executable, model} = state.config
    args = ["-I", script, "count", executable, model, Integer.to_string(observed)]

    port =
      Port.open({:spawn_executable, @python}, [
        :binary,
        :exit_status,
        :use_stdio,
        :stderr_to_stdout,
        {:line, 1024},
        args: args
      ])

    active = %{port: port, ref: Process.monitor(caller), from: from, value: nil}
    {:noreply, %{state | active: active}}
  rescue
    _ -> {:reply, {:error, :unavailable_model}, state}
  end

  def handle_call({:count, _}, _from, state), do: {:reply, {:error, :busy}, state}

  @impl true
  def handle_info({port, {:data, {:eol, line}}}, %{active: %{port: port} = active} = state) do
    case JSON.decode(line) do
      {:ok,
       %{
         "event" => "finished",
         "state" => "succeeded",
         "model_sha256" => @digest,
         "value" => value,
         "returncode" => 0
       }}
      when value in 0..9 ->
        {:noreply, %{state | active: %{active | value: value}}}

      _ ->
        {:noreply, state}
    end
  end

  def handle_info({:DOWN, ref, :process, _, _}, %{active: %{ref: ref} = active} = state) do
    try do
      Port.command(active.port, "cancel\n", [:nosuspend])
    rescue
      ArgumentError -> :ok
    end

    {:noreply, %{state | active: %{active | from: nil}}}
  end

  def handle_info({port, {:exit_status, code}}, %{active: %{port: port} = active} = state) do
    Process.demonitor(active.ref, [:flush])

    if active.from do
      result =
        if code == 0 and is_integer(active.value),
          do: {:ok, %{role: "count", value: active.value}},
          else: {:error, :model_failed}

      GenServer.reply(active.from, result)
    end

    {:noreply, %{state | active: nil}}
  end

  def handle_info(_, state), do: {:noreply, state}
end
