export type ModelDescriptor = {
  readonly id: string
  readonly name: string
  readonly modelFamily: string
  readonly supportsTemperature: boolean
  /** Null or absent when unknown. */
  readonly maxInputTokens?: number | null
  /** Null when unknown: the max tokens field then keeps its own ceiling. */
  readonly maxOutputTokens: number | null
}
