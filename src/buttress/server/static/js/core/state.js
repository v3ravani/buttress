/**
 * Reactive Central Application Store & Data Cache.
 */
import { API } from "./api.js";

const initialState = {
  activeView: "overview",
  project: null,
  selectedModule: null,
  selectedFindingId: null,
  selectedContract: null,
  graphPackageFilter: "all",
  cache: {
    graph: null,
    health: null,
    check: null,
    contracts: null,
    contractTypes: null,
  },
};

class Store {
  constructor() {
    this.state = { ...initialState, cache: { ...initialState.cache } };
    this.listeners = new Set();
    this.viewNavigator = null;
  }

  get() {
    return this.state;
  }

  set(partial) {
    this.state = { ...this.state, ...partial };
    this.listeners.forEach((fn) => fn(this.state));
  }

  subscribe(fn) {
    this.listeners.add(fn);
    return () => this.listeners.delete(fn);
  }

  invalidateCache(keys = null) {
    if (!keys) {
      this.state.cache = { graph: null, health: null, check: null, contracts: null, contractTypes: null };
    } else {
      for (const k of keys) {
        this.state.cache[k] = null;
      }
    }
  }

  setNavigator(fn) {
    this.viewNavigator = fn;
  }

  navigate(view, opts = {}) {
    if (opts.moduleId !== undefined) this.set({ selectedModule: opts.moduleId });
    if (opts.findingId !== undefined) this.set({ selectedFindingId: opts.findingId });
    if (opts.contractName !== undefined) this.set({ selectedContract: opts.contractName });
    if (this.viewNavigator) {
      this.viewNavigator(view);
    } else {
      window.location.hash = `#${view}`;
    }
  }

  async ensureProject(force = false) {
    if (!this.state.project || force) {
      const project = await API.getProject();
      this.set({ project });
    }
    return this.state.project;
  }

  async ensureGraph(force = false) {
    if (!this.state.cache.graph || force) {
      this.state.cache.graph = await API.getGraph();
    }
    return this.state.cache.graph;
  }

  async ensureCheck(force = false) {
    if (!this.state.cache.check || force) {
      this.state.cache.check = await API.runCheck();
    }
    return this.state.cache.check;
  }

  async ensureHealth(force = false) {
    if (!this.state.cache.health || force) {
      this.state.cache.health = await API.getHealth();
    }
    return this.state.cache.health;
  }

  async ensureContracts(force = false) {
    if (!this.state.cache.contracts || force) {
      this.state.cache.contracts = await API.getContracts();
    }
    return this.state.cache.contracts;
  }
}

export const store = new Store();
