import { expect } from '@jest/globals'
import { By, Key, until, type WebDriver, type WebElement } from 'selenium-webdriver'

import { assertNoAxeViolations } from './helpers/axe.js'
import { startChatServer, type ChatServer, type ClientFrame } from './helpers/chat-server.js'
import { buildChromeDriver } from './helpers/webdriver.js'

const model = (id: string, name: string, family: string) => ({
  id,
  name,
  model_family: family,
  supports_temperature: true,
  max_output_tokens: 4096,
})

const SONNET = model('us.anthropic.claude-sonnet-5', 'Claude Sonnet 5', 'Anthropic')
const QWEN = model('local:qwen3-coder', 'Qwen3 Coder', 'Qwen')
const LLAMA = model('local:llama-4', 'Llama 4', 'Meta')

// A Bedrock default plus an OpenAI-compatible one, as the server's bootstrap exposes them: id and label only.
const TWO_PROVIDERS = {
  modelId: SONNET.id,
  modelDisplayName: SONNET.name,
  overrideDefaults: { model_id: SONNET.id, max_tokens: 4096 },
  availableModels: [SONNET],
  availableModelGroups: [{ model_family: 'Anthropic', models: [SONNET] }],
  providers: [
    { id: 'bedrock', label: 'Amazon Bedrock' },
    { id: 'local', label: 'Local vLLM' },
  ],
  defaultProvider: 'bedrock',
  providerModels: { bedrock: [SONNET], local: [QWEN, LLAMA] },
}

const visibleElement = async (driver: WebDriver, locator: By): Promise<WebElement> => {
  const element = await driver.wait(async () => {
    for (const candidate of [...(await driver.findElements(locator))].reverse()) {
      if (await candidate.isDisplayed()) {
        return candidate
      }
    }
    return false
  }, 10_000)

  if (element === false) {
    throw new Error(`no visible element found for ${locator}`)
  }
  return element
}

const configUpdate = (frame: ClientFrame | undefined): Record<string, unknown> =>
  (frame?.config_overrides ?? {}) as Record<string, unknown>

const answer = (server: ChatServer, id: string, modelId: string, providerId: string) =>
  server.send({
    type: 'ai_response',
    message: `Answer ${id}`,
    message_id: id,
    tool_calls: [],
    tool_results: [],
    conversation_id: 'provider-conversation',
    metadata: {
      model_id: modelId,
      model_name: modelId === SONNET.id ? SONNET.name : QWEN.name,
      provider_id: providerId,
      tool_call_rounds: 0,
      total_tool_calls: 0,
      preprocessing_applied: false,
    },
  })

describe('E9 - provider selection', function () {
  let driver: WebDriver
  let server: ChatServer

  beforeAll(async () => {
    driver = await buildChromeDriver()
  })

  afterAll(async () => {
    await driver?.quit()
  })

  afterEach(async () => {
    await server?.close()
  })

  it('switches provider mid-conversation, scopes the model list and labels later replies', async () => {
    server = await startChatServer({ config: TWO_PROVIDERS })
    server.on('config_update', (frame) => {
      if (configUpdate(frame).provider === 'local') {
        server.send({
          type: 'config_updated',
          active_overrides: { provider: 'local', model_id: QWEN.id },
          applied_overrides: { provider: 'local', model_id: QWEN.id },
          rejected_overrides: [],
        })
      }
    })
    let replies = 0
    server.on('chat', () => {
      replies += 1
      if (replies === 1) answer(server, 'first', SONNET.id, 'bedrock')
      else answer(server, 'second', QWEN.id, 'local')
    })

    await driver.get(`${server.origin}/chat/ui`)
    const composer = await driver.wait(until.elementLocated(By.css('textarea')), 10_000)
    await composer.sendKeys('First question', Key.ENTER)
    await driver.wait(until.elementLocated(By.xpath("//*[@data-slot='answer-source'][contains(., 'Amazon Bedrock')]")), 10_000)

    await (await visibleElement(driver, By.css('[aria-label="Provider: Amazon Bedrock"]'))).click()
    await (await visibleElement(driver, By.xpath("//*[@role='menuitemradio'][normalize-space()='Local vLLM']"))).click()

    await driver.wait(() => server.sentOf('config_update').length === 1, 10_000)
    expect(configUpdate(server.sentOf('config_update')[0])).toEqual({ provider: 'local' })
    await visibleElement(driver, By.css('[aria-label="Provider: Local vLLM"]'))

    const settings = await visibleElement(driver, By.css('[aria-label="Model settings"]'))
    await driver.wait(async () => (await settings.getText()).includes(QWEN.name), 10_000)
    await settings.click()
    const families = await driver.findElements(By.xpath("//*[@role='menuitem'][normalize-space()='Qwen' or normalize-space()='Meta' or normalize-space()='Anthropic']"))
    expect(await Promise.all(families.map((family) => family.getText()))).toEqual(['Qwen', 'Meta'])
    await assertNoAxeViolations(driver)
    await driver.actions().sendKeys(Key.ESCAPE).perform()

    await composer.sendKeys('Second question', Key.ENTER)
    await driver.wait(until.elementLocated(By.xpath("//*[@data-slot='answer-source'][contains(., 'Local vLLM')]")), 10_000)
    const labels = await driver.findElements(By.css('[data-slot="answer-source"]'))
    const texts = (await Promise.all(labels.map((label) => label.getText()))).map((text) => text.replace(/\s+/g, ' '))
    expect(texts).toEqual(['Claude Sonnet 5 · Amazon Bedrock', 'Qwen3 Coder · Local vLLM'])
  })

  it('names a single provider next to the model without offering a choice', async () => {
    server = await startChatServer({
      config: { ...TWO_PROVIDERS, providers: [{ id: 'bedrock', label: 'Amazon Bedrock' }], providerModels: { bedrock: [SONNET] } },
    })

    await driver.get(`${server.origin}/chat/ui`)
    await visibleElement(driver, By.xpath("//*[@title='Models served by Amazon Bedrock']"))
    expect(await driver.findElements(By.css('[aria-label^="Provider:"]'))).toHaveLength(0)
  })
})
