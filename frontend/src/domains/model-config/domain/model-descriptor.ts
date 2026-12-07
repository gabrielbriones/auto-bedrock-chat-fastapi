export type ModelDescriptor = {
  readonly id: string
  readonly name: string
  readonly modelFamily: string
  readonly supportsTemperature: boolean
  readonly maxOutputTokens: number
}
